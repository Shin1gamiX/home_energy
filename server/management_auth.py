"""Local-only owner enrollment and server-side Management authentication."""
import argparse
import base64
from contextlib import contextmanager
import getpass
import hashlib
import hmac
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import threading
import time
import warnings


OWNER_FILE = Path('/etc/homeenergy-management/owner.json')
TOKEN_FILE = OWNER_FILE.with_name('ha.token')
SYSTEMD_DIRECTORY = Path('/run/credentials/homeenergy-management.service')
ITERATIONS = 600_000
IDLE_SECONDS = 900
ABSOLUTE_SECONDS = 8 * 3600
ATTEMPT_WINDOW = 300
CLIENT_LIMIT = 5
GLOBAL_LIMIT = 20
USERNAME = re.compile(r'[A-Za-z0-9._@-]{1,64}')


class Throttled(Exception):
    """No verification was attempted."""


def totp(secret, step):
    """RFC 6238, Google Authenticator defaults (SHA-1, 6 digits, 30 seconds)."""
    digest = hmac.digest(secret, step.to_bytes(8, 'big'), 'sha1')
    offset = digest[-1] & 15
    value = int.from_bytes(digest[offset:offset + 4], 'big') & 0x7fffffff
    return f'{value % 1_000_000:06d}'


def _matching_step(secret, code, now):
    if not isinstance(code, str) or not re.fullmatch('[0-9]{6}', code):
        return -1
    current = int(now // 30)
    matches = [step for step in (current - 1, current, current + 1)
               if step >= 0 and hmac.compare_digest(totp(secret, step), code)]
    return max(matches, default=-1)


def _derive(password_bytes, salt):
    return hashlib.pbkdf2_hmac('sha256', password_bytes, salt, ITERATIONS)


def _validate_login_name_password(username, password):
    if not isinstance(username, str) or not USERNAME.fullmatch(username):
        raise ValueError('Use 1–64 ASCII letters, digits or . _ @ - for the username.')
    # The browser's maxlength counts UTF-16 code units.
    if (not isinstance(password, str) or len(password) < 15 or len(password.encode('utf-16-le')) > 256
            or not password.strip() or password.casefold() == username.casefold()
            or any(c in password for c in '\r\n\0')):
        raise ValueError('Use a unique password of 15–128 characters, different from the username.')


def build_credentials(username, password, secret, used_step=-1):
    _validate_login_name_password(username, password)
    if type(secret) is not bytes or len(secret) != 20 or type(used_step) is not int or used_step < -1:
        raise ValueError('Invalid authenticator enrollment.')
    salt = secrets.token_bytes(24)
    return {
        'version': 1, 'username': username, 'algorithm': 'pbkdf2_sha256', 'iterations': ITERATIONS,
        'salt': salt.hex(), 'digest': _derive(password.encode(), salt).hex(),
        'totp': base64.b32encode(secret).decode('ascii'), 'used_step': used_step,
    }


def _validate_record(record):
    keys = {'version', 'username', 'algorithm', 'iterations', 'salt', 'digest', 'totp', 'used_step'}
    if (not isinstance(record, dict) or set(record) != keys
            or type(record['version']) is not int or record['version'] != 1
            or record['algorithm'] != 'pbkdf2_sha256'
            or type(record['iterations']) is not int or record['iterations'] != ITERATIONS
            or type(record['used_step']) is not int or not -1 <= record['used_step'] < 2 ** 63
            or any(not isinstance(record[k], str) for k in ('username', 'salt', 'digest', 'totp'))
            or not USERNAME.fullmatch(record['username'])
            or not re.fullmatch('[0-9a-f]{48}', record['salt'])
            or not re.fullmatch('[0-9a-f]{64}', record['digest'])
            or not re.fullmatch('[A-Z2-7]{32}', record['totp'])):
        raise ValueError('Invalid owner credentials.')


def _check_path(path):
    if (sys.platform != 'linux' or path.name not in ('owner.json', 'ha.token')
            or path.parent not in (OWNER_FILE.parent, SYSTEMD_DIRECTORY)):
        raise ValueError('Unsupported credential path.')
    systemd = path.parent == SYSTEMD_DIRECTORY
    if systemd and os.environ.get('CREDENTIALS_DIRECTORY') != str(SYSTEMD_DIRECTORY):
        raise ValueError('Expected a systemd credential directory.')
    for parent in reversed(path.parents):
        info = parent.lstat()
        mode = stat.S_IMODE(info.st_mode)
        # Without POSIX ACLs systemd assigns its read-only copy to the service UID.
        service_owned = (systemd and parent == path.parent and mode == 0o500
                         and info.st_uid == os.geteuid())
        if not stat.S_ISDIR(info.st_mode) or (info.st_uid != 0 and not service_owned) or mode & 0o022:
            raise ValueError('Unsafe credential directory.')
        private = mode in (0o500, 0o550) if systemd else mode == 0o700
        if parent == path.parent and not private:
            raise ValueError('Credential directory is not private.')
    return systemd


def _check_file(info, systemd):
    mode = stat.S_IMODE(info.st_mode)
    # systemd may give the service an ACL on a root-owned credential copy.
    valid = (info.st_uid == 0 and mode == 0o600)
    if systemd:
        valid = ((mode == 0o400 and info.st_uid in (0, os.geteuid()))
                 or (mode == 0o440 and info.st_uid == info.st_gid == 0))
    if not valid or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('Unsafe credential file.')


def read_private(path):
    path = Path(path)
    systemd = _check_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        _check_file(os.fstat(fd), systemd)
        data = stream.read(8193)
    if not data or len(data) > 8192:
        raise ValueError('Invalid credential size.')
    return data


def load_credentials(path):
    record = json.loads(read_private(path))
    _validate_record(record)
    return record


def enroll(ask, display, clock=time.time):
    """Return a record only after proof of possession. No network or QR service."""
    username = ask('Owner username (hidden, letters, digits, . _ @ -): ')
    password = ask('New password (15–128 characters): ')
    _validate_login_name_password(username, password)
    if password != ask('Repeat password: '):
        raise ValueError('Passwords differ.')
    secret = secrets.token_bytes(20)
    display('In Google Authenticator, choose + then Enter a setup key.')
    display('Account name: Home Energy. Key type: Time based.')
    display('Setup key: ' + base64.b32encode(secret).decode('ascii'))
    code = ask('Enter the six-digit Google Authenticator code (hidden): ')
    step = _matching_step(secret, code, clock())
    if step < 0:
        raise ValueError('Code not verified. Discard this new app entry and repeat setup.')
    return build_credentials(username, password, secret, used_step=step)


def _read_token(ask):
    token = ask('Home Assistant long-lived token (hidden): ')
    if not re.fullmatch('[!-~]{40,4096}', token):
        raise ValueError('Expected 40–4096 printable ASCII characters without spaces.')
    return token


def setup(path, rotate, action='setup'):
    path = Path(path)
    expected = TOKEN_FILE if action == 'token' else OWNER_FILE
    if sys.platform != 'linux' or os.geteuid() != 0 or path != expected:
        raise ValueError(f'Run as root on Linux with {expected}.')
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise ValueError('Setup requires a private interactive terminal without redirection.')

    import fcntl
    _check_path(path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            existing = path.lstat()
        except FileNotFoundError:
            existing = None
        if existing is not None:
            _check_file(existing, systemd=False)
            if not rotate:
                raise ValueError('Credential exists. Use --rotate to replace it.')
        elif rotate:
            raise ValueError('No previous credential to rotate.')
        print('Use a private, unrecorded terminal. Keep credentials secret.')
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            content = (_read_token(getpass.getpass) if action == 'token'
                       else json.dumps(enroll(getpass.getpass, print)))
        tmp = path.with_name('.credential-' + secrets.token_hex(12) + '.tmp')
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                os.fchmod(fd, 0o600)
                stream.write(content)
                stream.flush()
                os.fsync(fd)
            if rotate:
                os.replace(tmp, path)
            else:
                os.link(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        os.fsync(directory)
    finally:
        os.close(directory)
    print('Credential stored. Restart homeenergy-management.service to load new credentials.')
    if action == 'setup':
        print('For sign-in, wait for a new code. Clear the setup key from terminal scrollback.')
    else:
        print('Token format checked locally. Home Assistant access has not been tested.')


def _token_hash(token):
    if isinstance(token, str) and re.fullmatch('[A-Za-z0-9_-]{43}', token):
        return hashlib.sha256(token.encode('ascii')).digest()
    return None


class Auth:
    """One owner, one dedicated SQLite connection. Never store bearer tokens."""

    def __init__(self, credentials, db, clock=time.time):
        _validate_record(credentials)
        self.username = credentials['username'].encode('ascii')
        self.salt = bytes.fromhex(credentials['salt'])
        self.digest = bytes.fromhex(credentials['digest'])
        self.secret = base64.b32decode(credentials['totp'])
        self.owner = hashlib.sha256(json.dumps(credentials, sort_keys=True).encode()).digest()
        self.db = db
        self.clock = clock
        self.lock = threading.Lock()
        self.verifying = threading.Lock()
        with self._transaction():
            db.execute('CREATE TABLE IF NOT EXISTS auth_owner '
                       '(id INTEGER PRIMARY KEY CHECK(id=1), fingerprint BLOB, last_step INTEGER)')
            db.execute('CREATE TABLE IF NOT EXISTS auth_failures (client BLOB, attempted REAL)')
            db.execute('CREATE TABLE IF NOT EXISTS auth_sessions '
                       '(token_hash BLOB PRIMARY KEY, created REAL, active REAL)')
            if not self._current():
                db.execute('DELETE FROM auth_sessions')
                db.execute('DELETE FROM auth_failures')
                db.execute('INSERT OR REPLACE INTO auth_owner VALUES(1,?,?)',
                           (self.owner, credentials['used_step']))

    @contextmanager
    def _transaction(self):
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                yield
                self.db.execute('COMMIT')
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute('ROLLBACK')
                raise

    def _current(self):
        return self.db.execute('SELECT 1 FROM auth_owner WHERE id=1 AND fingerprint=?',
                               (self.owner,)).fetchone() is not None

    def _limit(self, client, now):
        self.db.execute('DELETE FROM auth_failures WHERE attempted <= ?', (now - ATTEMPT_WINDOW,))
        total, local = self.db.execute('SELECT COUNT(*), COUNT(CASE WHEN client=? THEN 1 END) '
                                       'FROM auth_failures', (client,)).fetchone()
        if total >= GLOBAL_LIMIT or local >= CLIENT_LIMIT:
            raise Throttled()

    def _verify(self, username, password, code, now):
        if (not all(isinstance(s, str) for s in (username, password, code))
                or len(username) > 64 or len(password) > 128):
            return -1
        try:
            name, phrase = username.encode(), password.encode()
        except UnicodeError:
            return -1
        # Always perform both checks for a well-formed submission.
        matches = hmac.compare_digest(self.username, name)
        matches &= hmac.compare_digest(self.digest, _derive(phrase, self.salt))
        step = _matching_step(self.secret, code, now)
        return step if matches else -1

    def _expire(self, now):
        self.db.execute('DELETE FROM auth_sessions WHERE active <= ? OR created <= ? OR active > ?',
                        (now - IDLE_SECONDS, now - ABSOLUTE_SECONDS, now))

    def login(self, username, password, code, client_ip):
        address = ipaddress.ip_address(client_ip)
        if address.version == 6:
            address = address.ipv4_mapped or ipaddress.ip_network((address, 64), strict=False).network_address
        client = hmac.digest(self.salt, address.packed, 'sha256')
        if not self.verifying.acquire(blocking=False):
            raise Throttled()
        try:
            with self._transaction():
                if not self._current():
                    return None
                now = self.clock()
                self._limit(client, now)
                step = self._verify(username, password, code, now)
                # Compare and consume the code in the same transaction as issuing the session.
                updated = self.db.execute('UPDATE auth_owner SET last_step=? WHERE id=1 AND last_step<?',
                                          (step, step))
                if not updated.rowcount:
                    self.db.execute('INSERT INTO auth_failures VALUES (?,?)', (client, now))
                    return None
                self.db.execute('DELETE FROM auth_failures WHERE client=?', (client,))
                self._expire(now)
                token = secrets.token_urlsafe(32)
                self.db.execute('INSERT INTO auth_sessions VALUES (?,?,?)', (_token_hash(token), now, now))
                return token
        finally:
            self.verifying.release()

    def session(self, token, touch=False):
        key = _token_hash(token)
        if not key:
            return 0
        with self._transaction():
            if not self._current():
                return 0
            now = self.clock()
            self._expire(now)
            row = self.db.execute('SELECT created, active FROM auth_sessions WHERE token_hash=?',
                                  (key,)).fetchone()
            if not row:
                return 0
            created, active = row
            if touch:
                active = now
                self.db.execute('UPDATE auth_sessions SET active=? WHERE token_hash=?', (now, key))
            return math.ceil(min(active + IDLE_SECONDS, created + ABSOLUTE_SECONDS) - now)

    def logout(self, token):
        key = _token_hash(token)
        if key:
            with self._transaction():
                self.db.execute('DELETE FROM auth_sessions WHERE token_hash=?', (key,))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['setup', 'token'])
    parser.add_argument('path', type=Path)
    parser.add_argument('--rotate', action='store_true', help='Replace the owner factors or the HA token.')
    args = parser.parse_args()
    try:
        setup(args.path, args.rotate, args.action)
    except (ValueError, OSError, EOFError, KeyboardInterrupt, getpass.GetPassWarning) as exc:
        sys.exit(str(exc) if type(exc) is ValueError else
                 'Setup did not complete. Check the directory, permissions and private terminal.')
