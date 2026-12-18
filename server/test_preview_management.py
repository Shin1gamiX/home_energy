"""Exercise the synthetic Management server on an ephemeral loopback port only."""
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from http.client import HTTPConnection
import json
from threading import Thread
import unittest

from management_ha import ALWAYS_CONFIRM, CONTROLS, WRITE_LIMITS
from preview_management import API, CHOICES, DEFAULTS, LOGIN, PROTECTED, PreviewServer


class FormFields(HTMLParser):
    """Compare rendered controls with the simulator's allowlist."""

    def __init__(self):
        super().__init__()
        self.editable = []
        self.protected = []
        self.options = {}
        self.limits = {}
        self.select = None

    def handle_starttag(self, tag, attrs):
        field = dict(attrs)
        if tag in ('select', 'input') and 'name' in field:
            self.editable.append(field['name'])
        if tag == 'input' and field.get('type') == 'number' and 'min' in field:
            self.limits[field['name']] = (int(field['min']), int(field['max']), int(field['step']))
        if tag == 'select':
            self.select = field.get('name')
            if self.select:
                self.options[self.select] = []
        if tag == 'option' and self.select:
            self.options[self.select].append(field['value'])
        if tag == 'dd':
            self.protected.append(field['id'])

    def handle_endtag(self, tag):
        if tag == 'select':
            self.select = None


class ManagementTest(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.server = PreviewServer(0, clock=lambda: self.now)
        thread = Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.cookie = ''

    def request(self, route, body=None, cookie=None, **headers):
        if body is not None:
            headers.setdefault('Origin', 'http://' + self.server.host)
            headers.setdefault('Content-Type', 'application/json')
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
        headers['Cookie'] = self.cookie if cookie is None else cookie
        conn = HTTPConnection(*self.server.server_address, timeout=15)
        try:
            conn.request('GET' if body is None else 'POST', route, body, headers)
            response = conn.getresponse()
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            data = response.read()
            if response.getheader('Content-Type') == 'application/json':
                data = json.loads(data)
            return response.status, data, response.getheader('Set-Cookie')
        finally:
            conn.close()

    def login(self):
        status, snapshot, cookie = self.request(API + 'login', LOGIN)
        self.assertEqual(status, 200)
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        self.cookie = cookie.split(';')[0]
        return snapshot

    def session(self):
        return self.request(API + 'session')[1]

    def test_signin_gallery_shares_dialog_without_starting_a_session(self):
        status, gallery, cookie = self.request('/signin-preview?lang=el&theme=dark')
        self.assertEqual(status, 200)
        self.assertIsNone(cookie)
        form = self.request('/management.html')[1]
        for asset in (b'/preview/management-signin.js', b'/preview/management-signin.css'):
            self.assertIn(asset, gallery)
            self.assertNotIn(asset, form)
            self.assertEqual(self.request(asset.decode())[0], 200)
        for body in (gallery, form):
            dialog = body.split(b'<dialog id="signin-status"', 1)[1].split(b'</dialog>', 1)[0]
            self.assertNotIn(b'<button', dialog)
            for state in (b'pending', b'granted', b'denied', b'unavailable'):
                self.assertEqual(dialog.count(b'data-state="' + state + b'"'), 1)
        self.assertFalse(self.session()['authenticated'])

    def test_form_matches_server_choices_and_protected_values(self):
        fields = FormFields()
        fields.feed(self.request('/management.html')[1].decode('utf-8'))
        self.assertCountEqual(fields.editable, DEFAULTS.keys())
        self.assertCountEqual(fields.editable, CONTROLS.keys())
        self.assertCountEqual(fields.protected, PROTECTED.keys())
        for key in ('cutoff', 'maxCharge', 'maxAC'):
            self.assertEqual(fields.limits[key], (*WRITE_LIMITS[key], 1))
        self.assertEqual(fields.options, {key: list(options) for key, options in CHOICES.items()})

    def save(self, changes, revision=0, scenario='online', cookie=None, confirmed=None, **extra):
        if confirmed is None:
            confirmed = sorted(ALWAYS_CONFIRM.intersection(changes)) if isinstance(changes, dict) else []
        body = dict(changes=changes, revision=revision, scenario=scenario, confirmed=confirmed, **extra)
        return self.request(API + 'save', body, cookie)[:2]

    def test_running_preview_preserves_cutoff_and_requires_explicit_review(self):
        initial = self.login()
        self.assertEqual(initial['previewBlocks']['online'], {'cutoff': 'running'})
        self.assertEqual(initial['previewBlocks']['standby'], {})
        self.assertEqual(initial['previewBlocks']['charging'], {'cutoff': 'running'})
        for scenario in ('online', 'charging'):
            self.assertEqual(self.save({'cutoff': 20}, scenario=scenario)[0], 409)
        for key, value in (('charge', 'PV Only'), ('maxCharge', 120), ('maxAC', 40)):
            self.assertEqual(self.save({'grid': 40, key: value}, scenario='charging')[0], 409)
            self.assertEqual(self.save({key: value}, scenario='charging', chargingConfirmed=1)[0], 400)
        changes = {'output': 'PV-Battery-Utility', 'grid': 40, 'return': 50,
                   'auxiliaryOutput': 'SBU', 'auxiliaryCharge': 'OSO',
                   'outputEnd': '06:00', 'chargeEnd': '07:00'}
        for invalid in ([], ['output'], ['grid', 'grid'], ['grid', {}], True):
            self.assertEqual(self.save(changes, scenario='charging', confirmed=invalid)[0], 400)
        self.assertEqual(self.session(), initial)
        status, saved = self.save(changes, scenario='charging')
        self.assertEqual((status, saved['remaining']), (200, 60))
        self.assertEqual(saved['values'], initial['values'] | changes)

    def test_charging_preview_accepts_reviewed_changes_and_rejects_equal_limits(self):
        initial = self.login()
        draft = dict(maxCharge=110, maxAC=45, charge='PV Only')
        for invalid in [dict(maxAC=100), dict(maxCharge=30), dict(maxCharge=40, maxAC=40)]:
            self.assertEqual(self.save(invalid, scenario='charging', chargingConfirmed=True)[0], 400)
        self.assertEqual(self.save(draft, scenario='charging', chargingConfirmed=True, confirmed=[])[0], 400)
        self.assertEqual(self.session(), initial)
        status, saved = self.save(draft, scenario='charging', chargingConfirmed=True)
        self.assertEqual((status, saved['remaining']), (200, 60))
        self.assertEqual(saved['values'], initial['values'] | draft)

    def test_authentication_and_logout(self):
        self.assertEqual(self.session(), {'authenticated': False})
        self.assertEqual(self.save({'grid': 32})[0], 401)
        self.assertEqual(self.request(API + 'activity', {})[0], 401)
        for key in LOGIN:
            status, result, cookie = self.request(API + 'login', LOGIN | {key: 'wrong'})
            self.assertEqual((status, result, cookie), (401, {'error': 'credentials'}, None))
        snapshot = self.login()
        self.assertEqual(snapshot['values'], DEFAULTS | PROTECTED)
        self.assertEqual((len(DEFAULTS), len(PROTECTED)), (16, 4))
        self.assertEqual(self.session(), snapshot)
        status, result, cookie = self.request(API + 'logout', {})
        self.assertEqual((status, result), (200, {'authenticated': False}))
        self.assertIn('Max-Age=0', cookie)
        self.assertEqual(self.session(), {'authenticated': False})

    def test_activity_extends_timeout_but_polling_does_not(self):
        self.assertEqual(self.login()['idleRemaining'], 900)
        self.now += 899
        self.assertEqual(self.session()['idleRemaining'], 1)
        self.assertEqual(self.request(API + 'activity', {})[1]['idleRemaining'], 900)
        self.now += 899.5
        self.assertEqual(self.session()['idleRemaining'], 1)
        self.now += .5
        self.assertEqual(self.session(), {'authenticated': False})
        self.assertEqual(self.save({'grid': 36})[0], 401)

    def test_all_editable_values_and_overnight_schedules(self):
        self.login()
        changes = {'output': 'PV-Battery-Utility', 'charge': 'PV Only',
                   'cutoff': 30, 'maxCharge': 160, 'maxAC': 100,
                   'grid': 40, 'return': 50, 'auxiliaryOutput': 'SBU', 'auxiliaryCharge': 'OSO',
                   'outputStart': '23:59', 'outputEnd': '07:25', 'chargeStart': '04:36',
                   'chargeEnd': '18:22', 'buzzer': 'Beeps Off', 'backlight': False, 'autoReturn': False}
        status, snapshot = self.save(changes, scenario='standby')
        self.assertEqual(status, 200)
        self.assertEqual(snapshot['values'], changes | PROTECTED)
        self.assertEqual(snapshot['revision'], 1)
        self.assertEqual(snapshot['remaining'], 60)
        self.assertEqual(self.session(), snapshot)

    def test_draft_time_with_output_off(self):
        self.login()
        self.assertEqual(self.save({'outputStart': '15:20'})[0], 200)

    def test_limit_minima_and_cooldown(self):
        self.login()
        changes = {'cutoff': 5, 'maxCharge': 11, 'maxAC': 10}
        status, snapshot = self.save(changes, scenario='standby')
        self.assertEqual(status, 200)
        self.assertEqual(snapshot['values'], DEFAULTS | PROTECTED | changes)
        self.assertEqual(self.save({'maxCharge': 20}, 1)[0], 429)
        self.now += 60
        self.assertEqual(self.save({'maxCharge': 20}, 1)[0], 200)

    def test_invalid_changes_leave_state_unchanged(self):
        snapshot = self.login()
        for changes in (None, [], {}, {'unknown': 1}, {'grid': 35}, {'grid': 35.5}, {'grid': '20'},
                        {'grid': 10}, {'grid': 45}, {'return': 34}, {'return': 101}, {'return': True},
                        {'cutoff': 4}, {'cutoff': 31}, {'cutoff': 10.1}, {'cutoff': 25, 'grid': 25},
                        {'maxCharge': 9}, {'maxCharge': 161}, {'maxCharge': 150.1}, {'maxCharge': ''},
                        {'maxAC': 9}, {'maxAC': 101}, {'maxAC': 30.5}, {'maxAC': None},
                        {'maxCharge': 40, 'maxAC': 41},
                        {'charge': 'anything'}, {'output': []}, {'auxiliaryOutput': 'SUB'},
                        {'auxiliaryCharge': 'SOF', 'chargeStart': '07:00', 'chargeEnd': '07:00'},
                        {'outputStart': '24:00'}, {'outputEnd': '1:22'}, {'chargeEnd': '17:60'},
                        {'backlight': 0}, {'autoReturn': 'false'},
                        *({'grid': 36, key: None} for key in PROTECTED)):
            with self.subTest(changes=changes):
                self.assertEqual(self.save(changes), (400, {'error': 'invalid'}))
        self.assertEqual(self.save({'grid': 36}, revision=False)[0], 400)
        self.assertEqual(self.save({'grid': 36}, scenario='unknown')[0], 400)
        self.assertEqual(self.session(), snapshot)

    def test_offline_never_changes_settings_or_starts_cooldown(self):
        snapshot = self.login()
        self.assertEqual(self.save({'grid': 33}, scenario='offline'), (503, {'error': 'offline'}))
        self.assertEqual(self.session(), snapshot)
        self.assertEqual(self.save({'grid': 33})[0], 200)

    def test_partial_save_lists_only_confirmed_changes(self):
        self.login()
        status, result = self.save({'grid': 40, 'return': 50}, scenario='partial')
        self.assertEqual((status, result['error'], result['applied']), (409, 'partial', ['return']))
        self.assertEqual(result['values'], self.session()['values'])
        self.assertEqual((result['values']['grid'], result['values']['return']), (35, 50))
        self.assertEqual((result['revision'], result['remaining']), (1, 60))
        self.assertEqual((result['reason'], result['connected']), ('connection', False))
        self.assertEqual((result['unconfirmed'], result['unsent']), (['grid'], []))
        self.assertEqual(self.save({'grid': 40}, 1)[0], 429)

    def test_timeout_and_disconnect_distinguish_skipped_priorities(self):
        self.login()
        for revision, scenario in enumerate(('timeout', 'partial')):
            self.server.demo.values.update(maxAC=40, charge='PV Only', output='PV-Battery-Utility')
            draft = dict(maxAC=50, charge='PV and Utility', output='PV-Utility-Battery')
            status, result = self.save(draft, revision, scenario)
            self.assertEqual((status, result['applied']), (409, ['maxAC']))
            self.assertEqual(result['unconfirmed'], ['charge'] if scenario == 'partial' else [])
            self.assertEqual(result['unsent'], ['output'] if scenario == 'partial' else ['charge', 'output'])
            self.assertEqual(self.session()['values']['maxAC'], 50)
            self.assertEqual(self.session()['values']['charge'], 'PV Only')
            self.now += 60

    def test_partial_never_confirms_single_or_invalid_intermediate_change(self):
        initial = self.login()['values']
        for revision, (changes, first) in enumerate((
                ({'grid': 40}, {}), ({'grid': 50, 'return': 60}, {'return': 60}),
                ({'maxCharge': 11, 'maxAC': 10}, {'maxAC': 10}))):
            status, result = self.save(changes, revision, 'partial')
            self.assertEqual((status, result['applied'], result['remaining']), (409, list(first), 60))
            initial.update(first)
            self.assertEqual(self.session()['values'], initial)
            self.now += 60

    def test_cooldown_survives_logout_and_detects_stale_revisions(self):
        self.login()
        self.assertEqual(self.save({'grid': 30})[0], 200)
        self.request(API + 'logout', {})
        self.now += 59.9
        self.assertEqual(self.login()['remaining'], 1)
        status, result = self.save({'grid': 32}, 1)
        self.assertEqual((status, result['error'], result['remaining']), (429, 'cooldown', 1))
        self.now += .1
        status, result = self.save({'grid': 32})
        self.assertEqual((status, result['error'], result['revision']), (409, 'conflict', 1))
        self.assertEqual(self.save({'grid': 32}, 1)[0], 200)

    def test_only_one_concurrent_save_can_succeed(self):
        self.login()
        first_cookie = self.cookie
        self.cookie = ''
        self.login()
        with ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(self.save, {'grid': grid}, cookie=cookie)
                     for grid, cookie in ((30, first_cookie), (31, self.cookie))]
        self.assertEqual(sorted(call.result()[0] for call in calls), [200, 429])
        self.assertEqual(self.session()['revision'], 1)
        self.assertEqual(self.session(), self.request(API + 'session', cookie=first_cookie)[1])

    def test_loopback_origin_and_json_boundary(self):
        self.assertEqual(self.server.server_address[0], '127.0.0.1')
        self.assertEqual(self.request('/', Host='example.invalid')[0], 403)
        for origin in ('null', '', 'https://' + self.server.host, 'http://127.0.0.1:20'):
            self.assertEqual(self.request(API + 'login', LOGIN, Origin=origin)[0], 403)
        self.assertEqual(self.request(API + 'login', LOGIN, **{'Content-Type': 'text/plain'})[0], 415)
        for bad in (b'{', b'\xff', b'[]', b'a' * 4097):
            self.assertEqual(self.request(API + 'login', bad)[0], 400)
        self.assertEqual(self.request(API + 'reset', {})[0], 404)

    def test_public_allowlist_and_synthetic_fixtures(self):
        for route in ('/server/preview_management.py', '/.git/config', '/collector-control.js',
                      '/history/../../app.js', '/api/preview/save', '/unlisted.html'):
            self.assertEqual(self.request(route)[0], 404)
        for route in ('/', '/history.html'):
            status, page, _ = self.request(route)
            self.assertEqual(status, 200)
            self.assertIn(b'simulated history', page)
            self.assertNotIn(b'collector-', page)
            self.assertNotIn(b'restart-dongle', page)
        self.assertEqual(self.request('/assets/solar-home.webp')[0], 200)
        self.assertEqual(self.request('/app.js?v=test')[0], 200)
        self.assertIn('values', self.request('/api/energy')[1])
        self.assertIn('reports', self.request('/reports/index.json')[1])
        index = self.request('/history/index.json')[1]
        self.assertIn('trends', index['energy_summary'])
        self.assertIn('points', self.request('/history/' + index['days'][0] + '.json')[1])


if __name__ == '__main__':
    unittest.main()
