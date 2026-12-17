"""Only in-memory test credentials, synthetic states and a loopback API."""
from http.client import HTTPConnection
import json
import secrets
import sqlite3
import threading
import time
import unittest

from management_auth import Auth, build_credentials, totp
from management_control import API, COOKIE, Management, Server, start_auth
from management_ha import MODE, MONITOR, Unavailable, entity, parse_snapshot
from test_management_ha import make_states


class Fixture:
    """No HA client. Update the synthetic entity map and record intended actions."""

    def __init__(self, writable=True):
        self.states = make_states()
        self.writable = writable
        self.online = True
        self.sent = []
        self.drop_at = None
        self.ignore = False

    def snapshot(self, deadline):
        if not self.online:
            raise Unavailable()
        return parse_snapshot(self.states.__getitem__, time.time())

    def apply_one(self, key, value, deadline):
        self.sent.append(key)
        if len(self.sent) == self.drop_at:
            raise Unavailable()
        if self.ignore:
            return
        if type(value) is bool:
            value = 'on' if value else 'off'
        self.states[entity(key)]['state'] = str(value)


class ManagementTest(unittest.TestCase):
    def setUp(self):
        self.now = 1800000001
        self.clock = lambda: self.now
        self.db = sqlite3.connect(':memory:', check_same_thread=False)
        self.sessions = sqlite3.connect(':memory:', check_same_thread=False)
        self.addCleanup(self.db.close)
        self.addCleanup(self.sessions.close)
        self.secret = secrets.token_bytes(20)
        self.login = dict(username='owner', password=secrets.token_urlsafe(27),
                          code=totp(self.secret, self.now // 30))
        self.credentials = build_credentials('owner', self.login['password'], self.secret)
        self.auth = Auth(self.credentials, self.sessions, self.clock)
        self.ha = Fixture()
        self.app = Management(self.auth, self.ha, self.db, self.clock)
        self.token = ''
        self.client = '192.0.2.34'
        status, result, self.token = self.app.request('login', '', self.login, self.client)
        self.assertEqual(status, 200)
        self.revision = result['revision']
        self.confirm = result['confirm']

    def save(self, changes, **extra):
        data = dict(changes=changes, revision=self.revision, **extra)
        data.setdefault('confirmed', [key for key in changes if key in self.confirm])
        return self.app.request('save', self.token, data, self.client)[:2]

    def test_writable_start_requires_fresh_login_without_clearing_limits(self):
        self.assertTrue(self.app._reserve(60))
        self.assertIsNone(self.auth.login('owner', self.login['password'], 'invalid', self.client))
        start_auth(self.credentials, self.sessions, writable=False)
        self.assertGreater(self.auth.session(self.token), 0)
        start_auth(self.credentials, self.sessions, writable=True)
        self.assertEqual(self.auth.session(self.token), 0)
        self.assertEqual(self.sessions.execute('SELECT COUNT(*) FROM auth_failures').fetchone()[0], 1)
        self.assertEqual(self.app.request('login', '', self.login, self.client)[0], 401)
        self.assertEqual(self.app.remaining(), 60)
        self.assertEqual(self.save({'maxCharge': 160})[0], 401)
        self.assertEqual(self.ha.sent, [])

    def test_inactive_session_and_readonly_mode_cannot_send(self):
        self.ha.writable = False
        self.assertEqual(self.save({'grid': 40})[0], 403)
        self.ha.writable = True
        self.app.request('logout', self.token, {}, self.client)
        self.assertEqual(self.save({'grid': 40})[0], 401)
        self.assertEqual(self.ha.sent, [])

    def test_policy_blocks_entire_batch_before_any_action(self):
        self.ha.states[MODE]['state'] = 'Mains'
        self.ha.states[entity('output')]['attributes'].update(
            blocked_by_inverter=True,
            warnings=["Changing this setting while inverter mode is 'Mains' may be unsafe."])
        status, result = self.save({'buzzer': 'Beeps Off', 'output': 'PV-Battery-Utility'})
        self.assertEqual((status, result['error']), (409, 'policy'))
        self.assertEqual(result['blocked']['output'], 'policy')
        self.assertEqual(self.app.remaining(), 0)
        self.assertEqual(self.ha.sent, [])

    def test_running_edits_require_confirmation_even_if_integration_does_not(self):
        self.ha.states[MODE]['state'] = 'Off-Grid'
        self.ha.states['binary_sensor.' + MONITOR + 'charging_active']['state'] = 'on'
        draft = {'grid': 40, 'return': 50, 'output': 'PV-Battery-Utility',
                 'auxiliaryOutput': 'SBU', 'auxiliaryCharge': 'OSO'}
        for key in draft:
            self.ha.states[entity(key)]['attributes'].update(
                requires_confirm=False,
                warnings=["Changing this setting while inverter mode is 'Off-Grid' may be unsafe."])
        draft.update(outputEnd='05:00', chargeEnd='07:00')
        for omitted in draft:
            confirmed = [k for k in draft if k != omitted]
            self.assertEqual(self.save(draft, confirmed=confirmed)[0], 400)
        self.assertEqual(self.ha.sent, [])
        self.assertEqual(self.app.remaining(), 0)
        status, result = self.save(draft)
        self.assertEqual((status, result['remaining']), (200, 60))
        self.assertCountEqual(self.ha.sent, draft)
        self.assertEqual(result['values']['cutoff'], 10)

    def test_new_warning_during_confirmed_batch_stops_remaining_writes(self):
        self.ha.states[MODE]['state'] = 'Mains'
        self.ha.states[entity('grid')]['attributes']['warnings'] = [
            "Changing this setting while inverter mode is 'Mains' may be unsafe."]
        apply = self.ha.apply_one

        def extra_warning(key, value, deadline):
            apply(key, value, deadline)
            self.ha.states[entity('grid')]['attributes']['warnings'].append('New warning')

        self.ha.apply_one = extra_warning
        status, result = self.save({'return': 50, 'grid': 40})
        self.assertEqual((status, result['error'], result['remaining']), (409, 'partial', 60))
        self.assertEqual(result['applied'], ['return'])
        self.assertEqual(self.ha.sent, ['return'])

    def test_offline_after_login_no_writes_or_cooldown(self):
        self.ha.online = False
        view = self.app.request('session', self.token, {}, self.client)[1]
        self.assertTrue(view['authenticated'])
        self.assertFalse(view['connected'])
        self.assertNotIn('values', view)
        self.assertEqual(self.save({'backlight': False}), (503, {'error': 'offline'}))
        self.assertEqual(self.app.remaining(), 0)
        self.assertEqual(self.ha.sent, [])

    def test_bad_draft_or_stale_revision(self):
        self.assertEqual(self.save({'grid': 46})[0], 400)
        self.assertEqual(self.save({'cutoff': 4})[0], 400)
        self.assertEqual(self.save({'grid': 40}, scenario='online')[0], 400)
        self.ha.states[entity('grid')]['state'] = '39'
        status, result = self.save({'backlight': False})
        self.assertEqual((status, result['error']), (409, 'conflict'))
        self.assertEqual(result['values']['grid'], 39)
        self.assertEqual(self.ha.sent, [])

    def test_live_charging_or_running_blocks_whole_batch(self):
        self.ha.states[MODE]['state'] = 'Mains'
        self.ha.states['binary_sensor.' + MONITOR + 'charging_active']['state'] = 'on'
        for key, value in (('charge', 'PV Only'), ('maxCharge', 160), ('maxAC', 100), ('cutoff', 20)):
            status, result = self.save({'backlight': False, key: value})
            self.assertEqual((status, result['error']), (409, 'policy'))
            self.assertEqual(result['blocked'][key], 'running' if key == 'cutoff' else 'charging')
        self.assertEqual(self.app.remaining(), 0)
        self.assertEqual(self.ha.sent, [])
        self.ha.states['binary_sensor.' + MONITOR + 'charging_active']['state'] = 'off'
        self.assertEqual(self.save({'charge': 'PV Only', 'maxCharge': 120, 'maxAC': 50})[0], 200)
        self.assertEqual(self.ha.sent, ['maxCharge', 'maxAC', 'charge'])

    def test_protected_and_out_of_bound_fields_never_dispatch(self):
        for key, value in [('batteryType', 'Li4'), ('inputMode', 'APL'), ('restartOverload', False),
                           ('restartTemperature', False), ('maxAC', 101), ('maxCharge', 161),
                           ('maxCharge', 20), ('cutoff', 31), ('maxAC', 9), ('maxAC', 10.1)]:
            with self.subTest(key=key):
                self.assertEqual(self.save({'backlight': False, key: value})[0], 400)
        self.assertEqual(self.app.remaining(), 0)
        self.assertEqual(self.ha.sent, [])

    def test_explicit_confirmation_required_exactly_for_sensitive_edits(self):
        for key, value in [('grid', 40), ('cutoff', 25), ('maxCharge', 160), ('maxAC', 100)]:
            payload = dict(changes={key: value}, revision=self.revision)
            self.assertEqual(self.app.request('save', self.token, payload, self.client)[0], 400)
            for bad in ([], [key, key], ['output'], [key, 'charge'], None, key, {}, [{}]):
                self.assertEqual(self.save(payload['changes'], confirmed=bad)[0], 400)
        self.assertEqual(self.ha.sent, [])
        self.assertEqual(self.app.remaining(), 0)
        payload = dict(changes={'charge': 'PV Only'}, revision=self.revision)
        self.assertEqual(self.app.request('save', self.token, payload, self.client)[0], 200)
        self.assertEqual(self.ha.sent, ['charge'])

    def test_new_limits_confirmed_in_order_with_cooldown(self):
        draft = {'cutoff': 5, 'grid': 8, 'return': 10, 'maxCharge': 10, 'maxAC': 10}
        status, result = self.save(draft)
        self.assertEqual((status, result['remaining']), (200, 60))
        self.assertEqual(self.ha.sent, ['cutoff', 'grid', 'return', 'maxAC', 'maxCharge'])
        self.assertEqual({key: result['values'][key] for key in draft}, draft)
        self.revision = result['revision']
        self.now += 59
        self.assertEqual(self.save({'maxCharge': 160})[0], 429)
        self.now += 1
        self.assertEqual(self.save({'maxCharge': 160, 'maxAC': 100})[0], 200)
        self.assertEqual(self.ha.sent[-2:], ['maxCharge', 'maxAC'])

    def test_safety_state_changes_during_batch_stop_unissued_writes(self):
        apply = self.ha.apply_one

        def starts_charging(key, value, deadline):
            apply(key, value, deadline)
            self.ha.states['binary_sensor.' + MONITOR + 'charging_active']['state'] = 'on'

        self.ha.apply_one = starts_charging
        status, result = self.save({'maxCharge': 10, 'maxAC': 10})
        self.assertEqual((status, result['error'], result['remaining']), (409, 'partial', 60))
        self.assertEqual(result['applied'], ['maxAC'])
        self.assertEqual(self.ha.sent, ['maxAC'])

    def test_new_confirmation_requirement_during_batch_stops_dispatch(self):
        apply = self.ha.apply_one

        def needs_confirmation(key, value, deadline):
            apply(key, value, deadline)
            self.ha.states[entity('charge')]['attributes']['requires_confirm'] = True

        self.ha.apply_one = needs_confirmation
        status, result = self.save({'maxAC': 10, 'charge': 'PV Only'})
        self.assertEqual((status, result['error']), (409, 'partial'))
        self.assertEqual(self.ha.sent, ['maxAC'])

    def test_confirmed_save_and_cooldown_across_instances(self):
        status, result = self.save({'grid': 49, 'return': 55})
        self.assertEqual((status, result['remaining']), (200, 60))
        self.assertEqual(self.ha.sent, ['return', 'grid'])
        self.revision = result['revision']
        self.app = Management(self.auth, self.ha, self.db, self.clock)
        self.now += 59
        self.assertEqual(self.save({'backlight': False})[0], 429)
        self.now += 1
        self.assertEqual(self.save({'backlight': False})[0], 200)

    def test_partial_save_never_replays_or_blindly_rolls_back(self):
        self.ha.drop_at = 2
        status, result = self.save({'grid': 40, 'buzzer': 'Beeps Off', 'backlight': False})
        self.assertEqual((status, result['error']), (409, 'partial'))
        self.assertEqual(result['applied'], ['grid'])
        self.assertEqual(result['values']['grid'], 40)
        self.assertFalse(result['connected'])
        self.assertEqual(self.app.remaining(), 60)
        self.assertEqual(self.ha.sent, ['grid', 'buzzer'])

    def test_reverted_field_is_not_reported_confirmed(self):
        apply = self.ha.apply_one

        def reverting(key, value, deadline):
            apply(key, value, deadline)
            if key == 'backlight':
                self.ha.states[entity('grid')]['state'] = '35'

        self.ha.apply_one = reverting
        status, result = self.save({'grid': 40, 'backlight': False, 'autoReturn': False})
        self.assertEqual((status, result['applied']), (409, ['backlight']))
        self.assertEqual(self.ha.sent, ['grid', 'backlight'])

    def test_no_readback_and_crash_reservation(self):
        self.ha.ignore = True
        status, result = self.save({'backlight': False})
        self.assertEqual((status, result['applied']), (409, []))
        self.now += 60
        self.assertTrue(self.app._reserve(132))
        self.assertEqual(self.save({'autoReturn': False})[0], 429)
        self.assertEqual(self.ha.sent, ['backlight'])

    def test_real_http_contract(self):
        self.now += 31
        self.login['code'] = totp(self.secret, self.now // 30)
        with Server(self.app, ['site.test'], 0) as server:
            thread = threading.Thread(target=server.serve_forever, args=(.03,), daemon=True)
            thread.start()
            try:
                def post(payload, action='login', **overrides):
                    headers = {'Host': 'site.test', 'X-Real-IP': self.client,
                               'Origin': 'https://site.test', 'Content-Type': 'application/json',
                               'X-Management-Request': '1', **overrides}
                    conn = HTTPConnection(*server.server_address, timeout=5)
                    try:
                        conn.request('POST', API + action, payload, headers)
                        response = conn.getresponse()
                        self.assertIn('no-store', response.getheader('Cache-Control'))
                        return response.status, json.loads(response.read()), response.getheader('Set-Cookie')
                    finally:
                        conn.close()

                payload = json.dumps(self.login)
                for header in [{'Origin': 'https://other.test'}, {'Host': 'other.test'},
                               {'X-Management-Request': ''}, {'Sec-Fetch-Site': 'cross-site'}]:
                    self.assertEqual(post(payload, **header)[0], 403)
                self.assertEqual(post('{"code":1,"code":2}')[0], 400)
                status, result, cookie = post(payload)
                self.assertEqual(status, 200)
                self.assertTrue(result['authenticated'])
                self.assertTrue(cookie.startswith(COOKIE + '='))
                self.assertIn('Path=/; Secure; HttpOnly; SameSite=Strict', cookie)
                self.assertNotIn(self.login['password'], json.dumps(result))
                self.assertEqual(post(payload)[0], 401)

                session = cookie.split(';', 1)[0]
                draft = {'maxCharge': 10, 'maxAC': 10, 'cutoff': 5}
                payload = json.dumps(dict(changes=draft, revision=result['revision'], confirmed=list(draft)))
                self.assertEqual(post(payload, 'save')[0], 401)
                self.assertEqual(post(payload, 'save', Cookie=session, Origin='https://other.test')[0], 403)
                self.assertEqual(self.ha.sent, [])
                status, result, _ = post(payload, 'save', Cookie=session)
                self.assertEqual((status, result['remaining']), (200, 60))
                self.assertEqual({key: result['values'][key] for key in draft}, draft)
                self.assertEqual(post(payload, 'save', Cookie=session)[0], 429)
                self.assertEqual(self.ha.sent, ['cutoff', 'maxAC', 'maxCharge'])
            finally:
                server.shutdown()
                thread.join()


if __name__ == '__main__':
    unittest.main()
