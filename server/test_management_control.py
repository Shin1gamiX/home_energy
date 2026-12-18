"""Only in-memory test credentials, synthetic states and a loopback API."""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import sqlite3
import threading
import time
import unittest
from unittest.mock import Mock, patch

from management_auth import Auth, build_credentials, totp
from management_control import API, COOKIE, Management, Server, start_auth
from management_ha import MODE, MONITOR, HomeAssistant, Unavailable, WriteNotSent, entity, parse_snapshot
from test_management_ha import CHARGE_WARNING, CHARGING, make_health, make_states, response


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

    def save_routing(self, delay, *, disconnect=None, late_confirmation=False):
        """Exercise the real adapter with the three reported edits and a simulated HA socket."""
        states = make_states(self.now)
        states[entity('maxAC')]['state'] = '40.0'
        states[entity('charge')]['state'] = 'PV Only'
        states[entity('output')]['state'] = 'PV-Battery-Utility'
        self.revision = parse_snapshot(states.__getitem__, self.now).revision
        health = make_health(self.now)
        writes = []

        def advance(seconds):
            self.now += seconds

        def connect(host, port, *, timeout):
            conn = Mock()

            def reply():
                (method, path), kwargs = conn.request.call_args
                if method == 'GET':
                    return response(states[path.removeprefix('/api/states/')])
                self.assertEqual(method, 'POST')
                body = json.loads(kwargs['body'])
                writes.append(body['entity_id'])
                advance(min(delay, timeout))
                if disconnect:
                    health['health']['checks'][disconnect]['state'] = 'down'
                if delay <= timeout or late_confirmation:
                    states[body['entity_id']]['state'] = str(body.get('value', body.get('option')))
                if delay > timeout:
                    raise TimeoutError()
                return response([])

            conn.getresponse.side_effect = reply
            return conn

        self.app.ha = HomeAssistant('sample', writable=True, connection=connect, health=lambda: health)
        timer = Mock(time=self.clock, monotonic=self.clock, sleep=advance)
        with patch('management_ha.time', timer), patch('management_control.time', timer):
            status, result = self.save({'output': 'PV-Utility-Battery', 'charge': 'PV and Utility', 'maxAC': 50})
        return status, result, writes

    def test_slow_routing_batch_completes_in_order_and_starts_cooldown_at_finish(self):
        for delay in (15.42, 25):
            with self.subTest(seconds_per_write=delay):
                start = self.now
                status, result, writes = self.save_routing(delay)
                self.assertEqual((status, result['remaining']), (200, 60))
                self.assertAlmostEqual(self.now - start, 3 * delay, places=5)
                self.assertEqual(writes, [entity('maxAC'), entity('charge'), entity('output')])
                self.assertEqual(result['values']['maxAC'], 50)
                self.assertEqual(result['values']['charge'], 'PV and Utility')
                self.assertEqual(result['values']['output'], 'PV-Utility-Battery')
                self.now += 60

    def test_lost_acknowledgement_rechecks_but_never_replays_or_continues(self):
        for confirmed in (False, True):
            with self.subTest(late_confirmation=confirmed):
                start = self.now
                status, result, writes = self.save_routing(31, late_confirmation=confirmed)
                self.assertEqual(self.now - start, 30)
                self.assertEqual((status, result['error'], result['reason']), (409, 'partial', 'timeout'))
                self.assertEqual(result['applied'], ['maxAC'] if confirmed else [])
                self.assertEqual(result['unconfirmed'], [] if confirmed else ['maxAC'])
                self.assertEqual(result['unsent'], ['charge', 'output'])
                self.assertEqual(result['values']['maxAC'], 50 if confirmed else 40)
                self.assertEqual(writes, [entity('maxAC')])
                self.assertEqual(self.app.remaining(), 60)
                self.now += 60

    def test_losing_vpn_or_dongle_during_write_stops_batch(self):
        for name in ('vpn', 'dongle'):
            with self.subTest(disconnect=name):
                status, result, writes = self.save_routing(15.42, disconnect=name)
                self.assertEqual((status, result['error'], result['reason']), (409, 'partial', 'connection'))
                self.assertFalse(result['connected'])
                self.assertEqual(result['applied'], [])
                self.assertEqual(result['unconfirmed'], ['maxAC'])
                self.assertEqual(result['unsent'], ['charge', 'output'])
                self.assertEqual(writes, [entity('maxAC')])
                self.assertEqual(self.app.remaining(), 60)
                self.now += 60

    def test_closed_socket_after_second_post_stops_before_third_command(self):
        states = self.ha.states
        writes = []

        class LocalHA(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, body):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def do_GET(self):
                self.reply(states[self.path.removeprefix('/api/states/')])

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                writes.append(data['entity_id'])
                if len(writes) == 1:
                    states[writes[0]]['state'] = str(data['value'])
                    self.reply([])
                # Close without any HTTP response to the second command.
                self.close_connection = True

        with HTTPServer(('127.0.0.1', 0), LocalHA) as server:
            worker = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
            worker.start()
            try:
                self.app.ha = HomeAssistant('sample', writable=True, health=lambda: make_health(time.time()),
                                            connection=lambda *a, **kw: HTTPConnection(*server.server_address, **kw))
                status, result = self.save(dict(maxAC=50, charge='PV and Utility', output='PV-Battery-Utility'))
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(writes, [entity('maxAC'), entity('charge')])
        self.assertEqual((status, result['reason'], result['connected']), (409, 'connection', False))
        self.assertEqual((result['applied'], result['unconfirmed'], result['unsent']),
                         (['maxAC'], ['charge'], ['output']))
        self.assertEqual(result['remaining'], 60)

    def test_health_loss_before_post_marks_current_and_later_commands_unsent(self):
        self.ha.apply_one = Mock(side_effect=WriteNotSent())
        status, result = self.save({'maxAC': 50, 'charge': 'PV Only'})
        self.assertEqual((status, result['reason'], result['connected']), (409, 'connection', False))
        self.assertEqual(result['applied'], [])
        self.assertEqual(result['unconfirmed'], [])
        self.assertEqual(result['unsent'], ['maxAC', 'charge'])
        self.ha.apply_one.assert_called_once()

    def test_batch_does_not_start_a_command_without_time_for_a_full_response(self):
        apply = self.ha.apply_one

        def slow_write_and_readback(key, value, deadline):
            apply(key, value, deadline)
            self.now += 35

        self.ha.apply_one = slow_write_and_readback
        with patch('management_control.time', Mock(monotonic=self.clock)):
            status, result = self.save({'maxAC': 50, 'charge': 'PV Only', 'output': 'PV-Battery-Utility'})
        self.assertEqual((status, result['reason'], result['remaining']), (409, 'deadline', 60))
        self.assertEqual(result['applied'], ['maxAC', 'charge'])
        self.assertEqual(result['unconfirmed'], [])
        self.assertEqual(result['unsent'], ['output'])
        self.assertEqual(self.ha.sent, ['maxAC', 'charge'])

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

    def enable_charging(self):
        self.ha.states[MODE]['state'] = 'Mains'
        self.ha.states['binary_sensor.' + MONITOR + 'charging_active']['state'] = 'on'
        for key in CHARGING:
            self.ha.states[entity(key)]['attributes']['warnings'] = [CHARGE_WARNING]

    def test_charging_requires_specific_review_and_each_changed_key(self):
        self.enable_charging()
        draft = {'charge': 'PV Only', 'maxCharge': 120, 'maxAC': 50}
        for key, value in draft.items():
            status, result = self.save({'backlight': False, key: value})
            self.assertEqual((status, result['error'], result['charging']), (409, 'conflict', True))
            self.assertEqual(self.save(draft, confirmed=sorted(CHARGING - {key}), chargingConfirmed=True)[0], 400)
        for bad in (1, 'true', [], None):
            self.assertEqual(self.save(draft, chargingConfirmed=bad)[0], 400)
        self.assertEqual(self.save({'backlight': False}, chargingConfirmed=True)[0], 409)
        self.assertEqual(self.save(draft | {'cutoff': 20}, chargingConfirmed=True)[1]['blocked']['cutoff'], 'running')
        self.assertEqual(self.app.remaining(), 0)
        self.assertEqual(self.ha.sent, [])
        status, result = self.save(draft, chargingConfirmed=True)
        self.assertEqual((status, result['remaining']), (200, 60))
        self.assertEqual(self.ha.sent, ['maxCharge', 'maxAC', 'charge'])
        self.revision = result['revision']
        self.assertEqual(self.save({'maxAC': 15}, chargingConfirmed=True)[0], 429)

    def test_charging_review_cannot_bypass_new_warning_fault_or_disconnect(self):
        draft = {'maxAC': 45, 'grid': 37}
        self.assertEqual(self.save(draft, chargingConfirmed=True)[0], 409)
        self.enable_charging()
        warnings = self.ha.states[entity('maxAC')]['attributes']['warnings']
        warnings.append('New warning')
        self.assertEqual(self.save(draft, chargingConfirmed=True)[1]['error'], 'policy')
        warnings.pop()
        for guard in ('fault_active', 'battery_protection_active', 'thermal_warning_active', 'load_protection_active'):
            state = self.ha.states['binary_sensor.' + MONITOR + guard]
            state['state'] = 'on'
            self.assertEqual(self.save(draft, chargingConfirmed=True)[1]['blocked']['maxAC'], 'fault')
            state['state'] = 'off'
        self.ha.online = False
        self.assertEqual(self.save(draft, chargingConfirmed=True)[0], 503)
        self.assertEqual(self.ha.sent, [])
        self.assertEqual(self.app.remaining(), 0)

    def test_charging_stops_during_save_leaves_later_charging_edits_unsent(self):
        self.enable_charging()
        apply = self.ha.apply_one

        def finish_charging(key, value, deadline):
            apply(key, value, deadline)
            self.ha.states['binary_sensor.' + MONITOR + 'charging_active']['state'] = 'off'
            for name in CHARGING:
                self.ha.states[entity(name)]['attributes']['warnings'] = []

        self.ha.apply_one = finish_charging
        status, result = self.save({'maxAC': 15, 'charge': 'PV Only'}, chargingConfirmed=True)
        self.assertEqual((status, result['reason'], result['remaining']), (409, 'policy', 60))
        self.assertEqual(result['unsent'], ['charge'])
        self.assertEqual(self.ha.sent, ['maxAC'])

    def test_protected_and_out_of_bound_fields_never_dispatch(self):
        for key, value in [('batteryType', 'Li4'), ('inputMode', 'APL'), ('restartOverload', False),
                           ('restartTemperature', False), ('maxAC', 101), ('maxCharge', 161),
                           ('maxCharge', 20), ('maxCharge', 30), ('maxAC', 100),
                           ('cutoff', 31), ('maxAC', 9), ('maxAC', 10.1)]:
            with self.subTest(key=key):
                self.assertEqual(self.save({'backlight': False, key: value})[0], 400)
        self.assertEqual(self.app.remaining(), 0)
        self.assertEqual(self.ha.sent, [])

    def test_explicit_confirmation_required_exactly_for_sensitive_edits(self):
        for key, value in [('grid', 40), ('cutoff', 25), ('maxCharge', 160), ('maxAC', 99), ('charge', 'PV Only')]:
            payload = dict(changes={key: value}, revision=self.revision)
            self.assertEqual(self.app.request('save', self.token, payload, self.client)[0], 400)
            for bad in ([], [key, key], ['output'], [key, 'charge'], None, key, {}, [{}]):
                self.assertEqual(self.save(payload['changes'], confirmed=bad)[0], 400)
        self.assertEqual(self.ha.sent, [])
        self.assertEqual(self.app.remaining(), 0)
        payload = dict(changes={'charge': 'PV Only'}, revision=self.revision, confirmed=['charge'])
        self.assertEqual(self.app.request('save', self.token, payload, self.client)[0], 200)
        self.assertEqual(self.ha.sent, ['charge'])

    def test_new_limits_confirmed_in_order_with_cooldown(self):
        draft = {'cutoff': 5, 'grid': 8, 'return': 10, 'maxCharge': 11, 'maxAC': 10}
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
        status, result = self.save({'maxCharge': 11, 'maxAC': 10})
        self.assertEqual((status, result['error'], result['remaining']), (409, 'partial', 60))
        self.assertEqual(result['reason'], 'policy')
        self.assertEqual(result['applied'], ['maxAC'])
        self.assertEqual(result['unconfirmed'], [])
        self.assertEqual(result['unsent'], ['maxCharge'])
        self.assertEqual(self.ha.sent, ['maxAC'])

    def test_new_confirmation_requirement_during_batch_stops_dispatch(self):
        apply = self.ha.apply_one
        self.ha.states[entity('buzzer')]['attributes']['requires_confirm'] = False

        def needs_confirmation(key, value, deadline):
            apply(key, value, deadline)
            self.ha.states[entity('buzzer')]['attributes']['requires_confirm'] = True

        self.ha.apply_one = needs_confirmation
        status, result = self.save({'maxAC': 10, 'buzzer': 'Beeps Off'}, confirmed=['maxAC'])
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
        self.assertEqual(result['reason'], 'connection')
        self.assertEqual(result['unconfirmed'], ['buzzer'])
        self.assertEqual(result['unsent'], ['backlight'])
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
        self.assertEqual(result['reason'], 'changed')
        self.assertEqual(result['unconfirmed'], ['grid'])
        self.assertEqual(result['unsent'], ['autoReturn'])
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
                draft = {'maxCharge': 11, 'maxAC': 10, 'cutoff': 5}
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
