"""One-owner Management API, bound to loopback behind the HTTPS reverse proxy."""
import argparse
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time

if __name__ == '__main__':
    # Isolated Python (-I) excludes even the script directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from management_auth import Auth, Throttled, load_credentials, read_private
from management_ha import (CHARGING_CONTROLS, HomeAssistant, Unavailable, WRITE_TIMEOUT,
                           WriteNotSent, WriteTimeout, needs_charging_review, plan)

API = '/api/management/'
COOKIE = '__Host-homeenergy-management'
COOLDOWN = 60
# A 9 s preflight plus dispatch must fit the 112 s proxy and 115 s browser limits.
SAVE_BUDGET = 96
STATE = Path('/var/lib/homeenergy-management')
ACTIONS = {'login', 'logout', 'activity', 'session', 'save'}


def start_auth(owner, db, writable):
    auth = Auth(owner, db)
    if writable:
        # A cookie issued by a previous read-only process must not gain write
        # privileges. Preserve consumed codes, throttling and the save deadline.
        with db:
            db.execute('DELETE FROM auth_sessions')
    return auth


class Management:
    """One writer for both domains and every browser session of this inverter."""

    def __init__(self, auth, ha, db, clock=time.time):
        self.auth, self.ha, self.db, self.clock = auth, ha, db, clock
        self.writer = threading.Lock()
        self.store = threading.Lock()
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS control (id INTEGER PRIMARY KEY CHECK(id=1), deadline REAL NOT NULL)')
            db.execute('INSERT OR IGNORE INTO control VALUES (1, 0)')

    def remaining(self):
        with self.store:
            deadline, = self.db.execute('SELECT deadline FROM control WHERE id=1').fetchone()
        return max(0, math.ceil(deadline - self.clock()))

    def _reserve(self, seconds):
        with self.store, self.db:
            # Commit before the first dispatch. A process crash cannot unlock a retry.
            self.db.execute('BEGIN IMMEDIATE')
            if not self.db.execute('UPDATE control SET deadline=? WHERE id=1 AND deadline<=?',
                                   (self.clock() + seconds, self.clock())).rowcount:
                return False
            return True

    def _finish(self):
        with self.store, self.db:
            self.db.execute('UPDATE control SET deadline=? WHERE id=1', (self.clock() + COOLDOWN,))

    def _view(self, token, snapshot, connected=True):
        idle = self.auth.session(token)
        if not idle:
            return {'authenticated': False, 'error': 'session'}
        return dict(authenticated=True, writable=self.ha.writable, idleRemaining=idle,
                    remaining=self.remaining(), connected=connected and snapshot is not None,
                    **(snapshot.public() if snapshot else {}))

    def request(self, action, token, data, client):
        if action == 'login':
            if set(data) != {'username', 'password', 'code'}:
                return 400, {'error': 'invalid'}, None
            try:
                issued = self.auth.login(data['username'], data['password'], data['code'], client)
            except Throttled:
                return 429, {'error': 'throttled'}, None
            if issued is None:
                return 401, {'error': 'credentials'}, None
            self.auth.logout(token)
            token = issued
        elif action == 'logout' and not data:
            self.auth.logout(token)
            return 200, {'authenticated': False}, ''
        elif action not in ('session', 'activity', 'save') or (action != 'save' and data):
            return 400, {'error': 'invalid'}, None
        elif not self.auth.session(token, touch=action != 'session'):
            if action == 'session':
                return 200, {'authenticated': False}, None
            return 401, {'error': 'session'}, None

        if action == 'save':
            status, result = self._save(token, data)
            return status, result, None
        try:
            snapshot = self.ha.snapshot(time.monotonic() + 9)
        except Unavailable:
            snapshot = None
        return 200, self._view(token, snapshot), token if action == 'login' else None

    def _save(self, token, data):
        if not self.ha.writable:
            return 403, {'error': 'readonly'}
        confirmed = data.get('confirmed', [])
        charging_confirmed = data.get('chargingConfirmed', False)
        if (set(data) - {'changes', 'revision', 'confirmed', 'chargingConfirmed'}
                or type(charging_confirmed) is not bool or not isinstance(data.get('changes'), dict)
                or not isinstance(confirmed, list) or not all(isinstance(k, str) for k in confirmed)
                or len(confirmed) != len(set(confirmed))
                or not isinstance(data.get('revision'), str) or not re.fullmatch('[0-9a-f]{64}', data['revision'])):
            return 400, {'error': 'invalid'}
        if not self.writer.acquire(blocking=False):
            return 429, {'error': 'busy'}
        try:
            try:
                before = self.ha.snapshot(time.monotonic() + 9)
            except Unavailable:
                return 503, {'error': 'offline'}
            if self.remaining():
                return 429, dict(self._view(token, before), error='cooldown')
            if before.revision != data['revision']:
                return 409, dict(self._view(token, before), error='conflict')
            try:
                keys = plan(before.values, data['changes'])
            except ValueError:
                return 400, {'error': 'invalid'}
            if any(k in before.blocked for k in keys):
                return 409, dict(self._view(token, before), error='policy')
            # Charging can change without altering a single setting in the revision.
            if charging_confirmed != needs_charging_review(keys, before.charging):
                return 409, dict(self._view(token, before), error='conflict')
            if set(confirmed) != set(keys).intersection(before.confirm):
                return 400, {'error': 'invalid'}
            if not self.auth.session(token):
                return 401, {'error': 'session'}
            if not self._reserve(SAVE_BUDGET + COOLDOWN):
                return 429, dict(self._view(token, before), error='cooldown')
            return self._dispatch(token, before, keys, data['changes'], confirmed, charging_confirmed)
        finally:
            self.writer.release()

    def _dispatch(self, token, current, keys, changes, confirmed, charging_confirmed):
        deadline = time.monotonic() + SAVE_BUDGET
        attempted = []
        reason = None
        connected = True
        try:
            for key in keys:
                if (key in current.blocked or (key in current.confirm and key not in confirmed)
                        or (key in CHARGING_CONTROLS and current.charging != charging_confirmed)
                        or not self.auth.session(token)):
                    reason = 'policy'
                    break
                # Don't start a new operation with only a fraction of its normal timeout.
                if deadline - time.monotonic() < WRITE_TIMEOUT:
                    reason = 'deadline'
                    break
                expected = current.values | {key: changes[key]}
                attempted.append(key)
                try:
                    self.ha.apply_one(key, changes[key], deadline)
                except WriteNotSent:
                    attempted.pop()
                    raise
                except WriteTimeout:
                    # The action can outlive the HTTP request. Reconcile once, read-only.
                    # Even a match here must not trigger the next write.
                    reason = 'timeout'
                    current = self.ha.snapshot(min(deadline, time.monotonic() + 9))
                    break
                # Revalidate protections and all settings after each non-atomic HA action.
                current = self.ha.snapshot(deadline)
                if current.values != expected:
                    reason = 'changed'
                    break
        except Unavailable:
            reason = 'connection'
            connected = False
        finally:
            self._finish()
        # A later action can also change an earlier field. Check the last complete snapshot.
        applied = [key for key in attempted if current.values[key] == changes[key]]
        # Never log submitted values, credentials, cookies, or HA response bodies.
        event = f'interrupted ({reason})' if reason else 'confirmed'
        print(f'Management save {event}, {len(applied)} of {len(keys)} verified', flush=True)
        result = self._view(token, current, connected)
        if not result['authenticated']:
            return 401, result
        if reason:
            return 409, dict(result, error='partial', reason=reason, applied=applied,
                             unconfirmed=[key for key in attempted if key not in applied],
                             unsent=keys[len(attempted):])
        return 200, result


def unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError('Duplicate key')
    return result


class Handler(BaseHTTPRequestHandler):
    timeout = 8
    server_version = 'Management'
    sys_version = ''

    def log_message(self, *args):
        pass

    def reply(self, status, result, cookie=None):
        data = json.dumps(result, allow_nan=False, separators=(',', ':')).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'private, no-store')
        self.send_header('Content-Length', str(len(data)))
        if cookie is not None:
            value = f'{COOKIE}={cookie}; Path=/; Secure; HttpOnly; SameSite=Strict'
            self.send_header('Set-Cookie', value if cookie else value + '; Max-Age=0')
        self.end_headers()
        self.wfile.write(data)

    def one(self, name):
        headers = self.headers.get_all(name, [])
        if len(headers) > 1:
            raise ValueError('Duplicate header')
        return headers[0] if headers else ''

    def parse(self):
        host = self.one('Host')
        origin = self.one('Origin')
        if (host not in self.server.hosts or self.one('X-Management-Request') != '1'
                or self.one('Sec-Fetch-Site') not in ('', 'same-origin')
                or ((self.command == 'POST' or origin) and origin != 'https://' + host)):
            raise PermissionError()
        client = str(ipaddress.ip_address(self.one('X-Real-IP')))
        if 'Transfer-Encoding' in self.headers or 'Content-Encoding' in self.headers:
            raise ValueError()
        size = self.one('Content-Length') or '0'
        if not re.fullmatch('[0-9]{1,4}', size) or int(size) > 4096:
            raise ValueError()
        if self.command == 'POST':
            if self.one('Content-Type').lower() != 'application/json' or not int(size):
                raise ValueError()
            raw = self.rfile.read(int(size))
            if len(raw) != int(size):
                raise ValueError()
            body = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)
            if not isinstance(body, dict):
                raise ValueError()
        else:
            if int(size):
                raise ValueError()
            body = {}
        cookies = SimpleCookie(self.one('Cookie'))
        token = cookies.get(COOKIE)
        return token.value if token else '', body, client

    def dispatch(self):
        action = self.path.removeprefix(API)
        if (not self.path.startswith(API) or action not in ACTIONS
                or (action == 'session') != (self.command == 'GET')):
            return self.reply(404, {'error': 'missing'})
        try:
            args = self.parse()
        except PermissionError:
            return self.reply(403, {'error': 'origin'})
        except (ValueError, RecursionError, CookieError, OSError):
            return self.reply(400, {'error': 'invalid'})
        try:
            result = self.server.management.request(action, *args)
        except Exception:
            # No exception bodies or untrusted input in the journal.
            print('Management request failed internally', flush=True)
            result = 503, {'error': 'unknown'}, None
        self.reply(*result)

    do_GET = dispatch
    do_POST = dispatch


class Server(ThreadingHTTPServer):
    def __init__(self, management, hosts, port=8778):
        self.management = management
        self.hosts = frozenset(hosts)
        super().__init__(('127.0.0.1', port), Handler)

    def handle_error(self, request, client_address):
        print('Management request closed unexpectedly', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'serve'))
    parser.add_argument('--host', action='append', default=[])
    parser.add_argument('--enable-writes', action='store_true')
    args = parser.parse_args()
    if args.action == 'check' and args.enable_writes:
        parser.error('check is read-only')
    if args.action == 'serve' and (not args.host or any(
            not re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]', host) for host in args.host)):
        parser.error('Provide each allowed HTTPS hostname with --host')
    directory = Path(os.environ.get('CREDENTIALS_DIRECTORY', '/etc/homeenergy-management'))
    owner = load_credentials(directory / 'owner.json')
    token = read_private(directory / 'ha.token').decode('ascii').rstrip('\n')
    if not re.fullmatch('[!-~]{40,4096}', token):
        raise ValueError('Invalid token')
    ha = HomeAssistant(token, writable=args.enable_writes)
    if args.action == 'check':
        snapshot = ha.snapshot(time.monotonic() + 10)
        print(f'Read-only check passed. {len(snapshot.values)} settings, '
              f'{len(snapshot.blocked)} temporarily restricted. No device action sent.')
        return
    os.umask(0o077)
    auth_db = sqlite3.connect(STATE / 'auth.sqlite3', check_same_thread=False)
    control_db = sqlite3.connect(STATE / 'control.sqlite3', check_same_thread=False)
    try:
        app = Management(start_auth(owner, auth_db, ha.writable), ha, control_db)
        with Server(app, args.host) as server:
            print('Management ready. Writes ' + ('enabled.' if ha.writable else 'disabled.'), flush=True)
            server.serve_forever()
    finally:
        auth_db.close()
        control_db.close()


if __name__ == '__main__':
    try:
        main()
    except (OSError, sqlite3.Error, ValueError, Unavailable, KeyError, TypeError):
        sys.exit('Management unavailable. Check private credentials, state directory, HA and telemetry.')
