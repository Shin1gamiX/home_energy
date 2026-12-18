"""Loopback-only Management demo. All credentials, settings and telemetry are fictional."""
import argparse
from datetime import datetime, timedelta
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import secrets
from threading import Lock
import time
from urllib.parse import urlsplit

# Share validation and operating rules. The preview never creates an HA connection.
from management_ha import (ALWAYS_CONFIRM, CHARGING_ADVISORY, CHARGING_CONTROLS, CHOICES as OPTIONS,
                           CONTROLS, RUNNING_CONFIRM, needs_charging_review, operating_restriction, plan)
from preview_connection import energy
from preview_history import (ATHENS, CACHEABLE_ASSETS, combine_days, preview_body, preview_days,
                             preview_reports, preview_summary, preview_trends)


ROOT = Path(__file__).resolve().parents[1]
ASSETS = CACHEABLE_ASSETS | {
    'index.html', 'history.html', 'interface.css', 'connection-status.css', 'connection-status.js',
    'themes/theme-loader.js', 'themes/schedule.js', 'themes/christmas/theme.css',
    'themes/christmas/theme.js', 'assets/solar-home.webp',
    'management.html', 'management.css', 'management.js', 'management-i18n.js',
    'preview/management-signin.js', 'preview/management-signin.css',
}
TYPES = {'.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.webp': 'image/webp'}
API = '/api/preview/'
LOGIN = {'username': 'demo', 'password': 'preview', 'code': '123456'}
DEMO_LOGIN = """
      <div class="demo-hint">
        <p data-copy="demoNotice"></p>
        <button type="button" class="text-action" id="fill" data-copy="fill"></button>
      </div>
"""
DEMO_SIMULATION = """
        <div class="simulation">
          <label for="scenario" data-copy="simulate"></label>
          <select id="scenario">
            <option value="online" data-copy="notCharging"></option>
            <option value="charging" data-copy="charging"></option>
            <option value="standby" data-copy="standby"></option>
            <option value="offline" data-copy="offline"></option>
            <option value="slow" data-copy="slow"></option>
            <option value="timeout" data-copy="timeout"></option>
            <option value="partial" data-copy="partial"></option>
          </select>
        </div>
"""
IDLE = 15 * 60
COOLDOWN = 60
CHOICES = {key: choices for key, choices in OPTIONS.items() if key in CONTROLS}
TIMES = ('outputStart', 'outputEnd', 'chargeStart', 'chargeEnd')
DEFAULTS = {
    **{key: choices[0] for key, choices in CHOICES.items()},
    **dict.fromkeys(TIMES, '00:00'),
    'grid': 35, 'return': 45, 'backlight': True, 'autoReturn': True,
    'cutoff': 10, 'maxCharge': 100, 'maxAC': 30,
}
PROTECTED = {
    'batteryType': 'Li2', 'inputMode': 'UPS', 'restartOverload': True, 'restartTemperature': True,
}


def simulated_blocks(scenario):
    mode = 'Standby' if scenario == 'standby' else 'Mains'
    guards = {'charging_active': scenario == 'charging'}
    blocked = {}
    for key in CONTROLS:
        unsafe = key in RUNNING_CONFIRM or key == 'cutoff'
        warnings = []
        if unsafe and mode == 'Mains':
            warnings.append("Changing this setting while inverter mode is 'Mains' may be unsafe.")
        if guards['charging_active'] and key in CHARGING_CONTROLS:
            warnings.append(CHARGING_ADVISORY)
        attrs = dict(unsafe_while_running=unsafe, warnings=warnings)
        reason = operating_restriction(key, attrs, guards, mode)
        if reason:
            blocked[key] = reason
    return blocked


SCENARIOS = {key: simulated_blocks(key)
             for key in ('online', 'charging', 'standby', 'offline', 'slow', 'timeout', 'partial')}


class Demo:
    """One simulated inverter, shared by every session on this server."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = Lock()
        self.sessions = {}
        self.values = DEFAULTS | PROTECTED
        self.revision = 0
        self.unlock = 0

    def request(self, action, token, body):
        with self.lock:
            now = self.clock()
            self.sessions = {key: expiry for key, expiry in self.sessions.items() if expiry > now}

            def snapshot():
                return dict(authenticated=True, values=self.values.copy(), revision=self.revision,
                            previewBlocks=SCENARIOS, confirm=sorted(ALWAYS_CONFIRM),
                            remaining=max(0, math.ceil(self.unlock - now)),
                            idleRemaining=math.ceil(self.sessions[token] - now))

            if action == 'login':
                if body != LOGIN:
                    return 401, {'error': 'credentials'}, None
                self.sessions.pop(token, None)
                token = secrets.token_urlsafe(32)
                self.sessions[token] = now + IDLE
                return 200, snapshot(), token
            if action in ('logout', 'activity') and body != {}:
                return 400, {'error': 'invalid'}, None
            if action == 'logout':
                self.sessions.pop(token, None)
                return 200, {'authenticated': False}, ''
            if token not in self.sessions:
                if action == 'session':
                    return 200, {'authenticated': False}, None
                return 401, {'error': 'session'}, None
            if action != 'session':
                self.sessions[token] = now + IDLE
            if action in ('session', 'activity'):
                return 200, snapshot(), None
            charging_confirmed = body.get('chargingConfirmed', False)
            required = {'changes', 'revision', 'scenario', 'confirmed'}
            if (action != 'save' or set(body) - {'chargingConfirmed'} != required
                    or type(charging_confirmed) is not bool
                    or type(body['revision']) is not int
                    or not isinstance(body['scenario'], str) or body['scenario'] not in SCENARIOS):
                return 400, {'error': 'invalid'}, None
            if self.unlock > now:
                return 429, dict(error='cooldown', **snapshot()), None
            if body['revision'] != self.revision:
                return 409, dict(error='conflict', **snapshot()), None
            changes = body['changes']
            try:
                order = plan(self.values, changes)
            except ValueError:
                return 400, {'error': 'invalid'}, None
            if body['scenario'] == 'offline':
                return 503, {'error': 'offline'}, None
            if any(key in SCENARIOS[body['scenario']] for key in order):
                return 409, dict(error='policy', **snapshot()), None
            if charging_confirmed != needs_charging_review(order, body['scenario'] == 'charging'):
                return 409, dict(error='conflict', **snapshot()), None
            confirmed = body['confirmed']
            if (not isinstance(confirmed, list) or not all(isinstance(k, str) for k in confirmed)
                    or sorted(confirmed) != sorted(ALWAYS_CONFIRM.intersection(order))):
                return 400, {'error': 'invalid'}, None
            scenario = body['scenario']
            if scenario == 'slow':
                time.sleep(15.42)
                now = self.clock()
            if scenario in ('partial', 'timeout'):
                # Late readback confirms the first write. A dropped connection
                # leaves one attempted write unresolved and skips the rest.
                count = 1 if scenario == 'timeout' or len(order) > 1 else 0
                changes = {key: changes[key] for key in order[:count]}
            self.values.update(changes)
            self.revision += 1
            self.unlock = now + COOLDOWN
            if scenario in ('partial', 'timeout'):
                dropped = scenario == 'partial'
                attempted = count + int(dropped)
                return 409, dict(error='partial', applied=order[:count], connected=not dropped,
                                 reason='connection' if dropped else 'timeout',
                                 unconfirmed=order[count:attempted], unsent=order[attempted:],
                                 **snapshot()), None
            return 200, snapshot(), None


def preview_html(path):
    html = path.read_text(encoding='utf-8')
    if path.name == 'management.html':
        html = html.replace('<!-- preview-login -->', DEMO_LOGIN)
        html = html.replace('<!-- preview-simulation -->', DEMO_SIMULATION)
        html = re.sub(r'autocomplete="[^"]+"', 'autocomplete="off"', html)
        html = html.replace('<script src="management.js">',
                            '<script src="management-demo.js"></script>\n<script src="management.js">')
    if path.name == 'index.html':
        html = re.sub(r'<dialog id="collector-dialog".*?</dialog>', '', html, flags=re.S)
        html = re.sub(r'<script src="collector-control\.js[^>]+></script>', '', html)
        html = re.sub(r'<button id="restart-dongle"[^>]*>[^<]+</button>', '', html)
    if path.name in ('index.html', 'history.html'):
        marker = '<main class="dashboard">'
        label = 'Design preview · simulated history, not live inverter data.'
        html = html.replace(marker, marker + f'<p data-i18n="{label}">{label}</p>', 1)
    return html.encode('utf-8')


def day_cutoff(day, cutoff):
    start = datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=ATHENS)
    return min(cutoff, int((start + timedelta(days=1)).timestamp()))


def history_index(now, cutoff, days):
    summaries = [preview_summary(day, day_cutoff(day, cutoff)) for day in days]
    summary = combine_days(summaries, cutoff)
    summary['trends'] = preview_trends(now.strftime('%Y-%m-%d'))
    return dict(days=days, updated_at=cutoff, mode_recorded_from=summaries[0]['from'],
                energy_summary=summary)


class Preview(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def reply(self, status, payload, token=None, content_type='application/json'):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, allow_nan=False, separators=(',', ':')).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type + ('; charset=utf-8' if content_type.startswith('text/') else ''))
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('Content-Security-Policy',
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        if token is not None:
            cookie = f'{self.server.cookie}={token}; Path=/api/preview/; HttpOnly; SameSite=Strict'
            self.send_header('Set-Cookie', cookie if token else cookie + '; Max-Age=0')
        self.end_headers()
        self.wfile.write(payload)

    def valid_host(self):
        return self.headers.get_all('Host') == [self.server.host]

    def api(self, action, body):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get('Cookie', ''))
        except CookieError:
            cookies.clear()
        session = cookies.get(self.server.cookie)
        self.reply(*self.server.demo.request(action, session.value if session else None, body))

    def do_GET(self):
        if not self.valid_host():
            return self.reply(403, {'error': 'host'})
        route = urlsplit(self.path).path
        if route == '/signin-preview':
            body = preview_html(ROOT / 'management.html')
            body = body.replace(b'<head>', b'<head><script src="/preview/management-signin.js"></script>')
            body = body.replace(b'</head>', b'<link rel="stylesheet" href="/preview/management-signin.css"></head>')
            return self.reply(200, body, content_type='text/html')
        if route == '/management-demo.js':
            script = 'window.managementDemo = Object.freeze(' + json.dumps(LOGIN) + ');'
            return self.reply(200, script.encode(), content_type='text/javascript')
        if route == API + 'session':
            return self.api('session', {})
        name = 'index.html' if route == '/' else route.removeprefix('/')
        if name in ASSETS:
            path = ROOT / name
            if path.is_file() and path.resolve() == path:
                body = preview_html(path) if path.suffix == '.html' else path.read_bytes()
                return self.reply(200, body, content_type=TYPES[path.suffix])
        now = datetime.now(ATHENS)
        cutoff = int(now.timestamp() // 5) * 5
        if route == '/api/energy':
            return self.reply(200, energy('live', cutoff))
        if route == '/reports/index.json':
            return self.reply(200, preview_reports(cutoff))
        if route.startswith('/history/'):
            days = preview_days(now)
            if route == '/history/index.json':
                return self.reply(200, history_index(now, cutoff, days))
            day = route.removeprefix('/history/').removesuffix('.json')
            if day in days and route.endswith('.json'):
                body, _ = preview_body(day, day_cutoff(day, cutoff))
                return self.reply(200, body)
        self.reply(404, {'error': 'missing'})

    def do_POST(self):
        if not self.valid_host() or self.headers.get_all('Origin') != ['http://' + self.server.host]:
            return self.reply(403, {'error': 'origin'})
        if self.path not in {API + action for action in ('login', 'logout', 'activity', 'save')}:
            return self.reply(404, {'error': 'missing'})
        if self.headers.get_content_type() != 'application/json':
            return self.reply(415, {'error': 'invalid'})
        sizes = self.headers.get_all('Content-Length', [])
        if ('Transfer-Encoding' in self.headers or len(sizes) != 1
                or not re.fullmatch(r'[0-9]{1,4}', sizes[0]) or int(sizes[0]) > 4096):
            return self.reply(400, {'error': 'invalid'})
        try:
            body = json.loads(self.rfile.read(int(sizes[0])).decode('utf-8'))
        except (ValueError, RecursionError):
            return self.reply(400, {'error': 'invalid'})
        if not isinstance(body, dict):
            return self.reply(400, {'error': 'invalid'})
        self.api(self.path.removeprefix(API), body)


class PreviewServer(ThreadingHTTPServer):
    def __init__(self, port=8776, clock=time.monotonic):
        super().__init__(('127.0.0.1', port), Preview)
        self.host = f'127.0.0.1:{self.server_port}'
        self.cookie = f'energy_demo_{self.server_port}'
        self.demo = Demo(clock)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8776)
    parser.add_argument('--routing-example', action='store_true', help='Start with solar-only charging and a 40 A AC limit.')
    args = parser.parse_args()
    with PreviewServer(args.port) as server:
        if args.routing_example:
            server.demo.values.update(maxAC=40, charge='PV Only', output='PV-Battery-Utility')
        print(f'Local synthetic preview at http://{server.host}/management.html', flush=True)
        server.serve_forever()
