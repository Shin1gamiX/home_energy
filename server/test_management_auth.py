"""Synthetic-only owner, TOTP, throttling and session checks. No files or HA calls."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import secrets
import sqlite3
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import management_auth as auth


class EnrollmentTests(unittest.TestCase):
    def test_rfc_6238_sha1_vectors_last_six_digits(self):
        # The RFC's public test seed and expected values, reduced to six digits.
        for timestamp, expected in ((59, '287082'), (1111111109, '081804'),
                                    (1111111111, '050471'), (1234567890, '005924'),
                                    (2000000000, '279037'), (20000000000, '353130')):
            self.assertEqual(auth.totp(b'12345678901234567890', timestamp // 30), expected)

    def test_private_enrollment_and_consumed_first_code(self):
        now = 1710000000
        password = secrets.token_hex(16)
        secret = secrets.token_bytes(20)
        entered = iter(['example', password, password, auth.totp(secret, now // 30)])
        transcript = []
        with patch.object(auth.secrets, 'token_bytes', side_effect=[secret, secrets.token_bytes(24)]):
            record = auth.enroll(lambda _: next(entered), transcript.append, clock=lambda: now)
        self.assertIn('Setup key: ' + base64.b32encode(secret).decode(), transcript)
        self.assertNotIn(password, json.dumps(record) + str(transcript))
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        owner = auth.Auth(record, db, clock=lambda: now)
        self.assertIsNone(owner.login('example', password, auth.totp(secret, now // 30), '192.0.2.1'))
        now += 30
        self.assertTrue(owner.login('example', password, auth.totp(secret, now // 30), '192.0.2.1'))

    def test_invalid_owner_enrollment_fails_before_publication(self):
        password = secrets.token_hex(16)
        for entries in (['', password], ['abc', 'too short'], ['a b', password],
                        ['owner', ' ' * 20], ['owner', 'x' * 129], ['owner', password, 'mismatch'],
                        ['owner', password, password, 'abcdef']):
            supplied = iter(entries)
            with self.assertRaises(ValueError):
                auth.enroll(lambda _: next(supplied), lambda _: None)

    def test_token_format_is_private_ascii(self):
        for size in (40, 4096):
            value = secrets.token_hex(size // 2)
            self.assertEqual(auth._read_token(lambda _: value), value)
        for value in ('x' * 39, 'x' * 4097, 'x' * 40 + '\n', 'x' * 40 + ' ', 'x' * 40 + 'é',
                      'x' * 40 + '\0', 'x' * 40 + '\t', 'x' * 40 + '\x7f'):
            with self.assertRaises(ValueError):
                auth._read_token(lambda _: value)

    def test_source_file_and_systemd_acl_are_distinct(self):
        def info(mode, links=1, uid=0):
            return SimpleNamespace(st_mode=mode, st_uid=uid, st_gid=0, st_nlink=links)
        auth._check_file(info(stat.S_IFREG | 0o600), systemd=False)
        auth._check_file(info(stat.S_IFREG | 0o440), systemd=True)
        for unsafe in (info(stat.S_IFREG | 0o440), info(stat.S_IFREG | 0o640),
                       info(stat.S_IFREG | 0o600, uid=1), info(stat.S_IFREG | 0o600, links=2),
                       info(stat.S_IFLNK | 0o600), info(stat.S_IFDIR | 0o600)):
            with self.assertRaises(ValueError):
                auth._check_file(unsafe, systemd=False)
        with self.assertRaises(ValueError):
            auth._check_file(info(stat.S_IFREG | 0o444), systemd=True)

    def test_terminal_and_path_checks_before_prompt(self):
        with patch.object(auth.getpass, 'getpass') as prompt:
            with self.assertRaises(ValueError):
                auth.setup(auth.OWNER_FILE, False, 'token')
            with patch.object(auth.sys.stdin, 'isatty', return_value=False):
                with self.assertRaises(ValueError):
                    auth.setup(auth.TOKEN_FILE, False, 'token')
            prompt.assert_not_called()

    def test_credential_directory_owner_checks(self):
        with patch.object(auth.sys, 'platform', 'linux'), patch.object(auth.os, 'geteuid', return_value=42,
                                                                       create=True), \
                patch.dict(auth.os.environ, CREDENTIALS_DIRECTORY=str(auth.SYSTEMD_DIRECTORY)), \
                patch.object(auth.Path, 'lstat', autospec=True) as inspect:
            for user, mode, accepted in ((0, 0o550, True), (42, 0o500, True), (42, 0o700, False),
                                         (43, 0o500, False), (0, 0o555, False)):
                root = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
                leaf = SimpleNamespace(st_mode=stat.S_IFDIR | mode, st_uid=user)
                inspect.side_effect = lambda path: leaf if path == auth.SYSTEMD_DIRECTORY else root
                path = auth.SYSTEMD_DIRECTORY / 'owner.json'
                if accepted:
                    self.assertTrue(auth._check_path(path))
                else:
                    with self.assertRaises(ValueError):
                        auth._check_path(path)


class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.username = 'owner.example'
        cls.password = secrets.token_hex(16)
        # Deterministic steps avoid accidental 6-digit collisions in the skew tests.
        cls.secret = bytes(range(20))
        cls.record = auth.build_credentials(cls.username, cls.password, cls.secret)

    def setUp(self):
        self.now = 1710000000.0
        self.db = sqlite3.connect(':memory:', check_same_thread=False)
        self.addCleanup(self.db.close)
        self.start()

    def tearDown(self):
        self.assertFalse(self.db.in_transaction)

    def start(self):
        self.owner = auth.Auth(self.record, self.db, clock=lambda: self.now)

    def login(self, ip='192.0.2.1', shift=0):
        code = auth.totp(self.secret, int(self.now // 30) + shift)
        return self.owner.login(self.username, self.password, code, ip)

    def test_validate_record_and_derive(self):
        with patch.object(auth, 'read_private', return_value=json.dumps(self.record).encode()):
            self.assertEqual(auth.load_credentials(auth.OWNER_FILE), self.record)
        for edits in ({'iterations': 1}, {'digest': ''}, {'version': True}, {'used_step': -2},
                      {'username': None}, {'totp': '#'}, {'unexpected': 'extra'}):
            with self.assertRaises(ValueError):
                auth.Auth(self.record | edits, self.db)
        self.assertNotEqual(self.record['salt'],
                            auth.build_credentials(self.username, self.password, self.secret)['salt'])

    def test_invalid_factor_is_generic_and_never_consumes_code(self):
        code = auth.totp(self.secret, int(self.now // 30))
        for username, password, otp in (('other', self.password, code),
                                        (self.username, 'incorrect', code),
                                        (self.username, self.password, '12345'),
                                        (self.username, None, code)):
            self.assertIsNone(self.owner.login(username, password, otp, '192.0.2.1'))
        self.assertTrue(self.login())

    def test_single_use_and_no_plaintext_session_in_sqlite(self):
        token = self.login()
        self.assertTrue(token)
        self.assertEqual(self.owner.session(token), 900)
        stored = self.db.execute('SELECT token_hash FROM auth_sessions').fetchone()[0]
        self.assertEqual(stored, hashlib.sha256(token.encode()).digest())
        self.start()
        self.assertIsNone(self.login('192.0.2.2'))
        self.assertEqual(self.owner.session(token), 900)
        self.owner.logout(token)
        for value in (token, '', None, 'x' * 43, 'bad token'):
            self.assertEqual(self.owner.session(value), 0)

    def test_step_window_and_replay_high_water_mark(self):
        self.assertIsNone(self.login(shift=-2))
        self.assertIsNone(self.login(shift=2))
        self.assertTrue(self.login(shift=-1))
        self.assertTrue(self.login(shift=1))
        self.assertIsNone(self.login(shift=0))

    def test_simultaneous_same_code_yields_one_session(self):
        def attempt(_):
            try:
                return self.login()
            except auth.Throttled:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(bool(t) for t in pool.map(attempt, range(2))), 1)

    def test_idle_deadline_and_wall_clock_regression(self):
        token = self.login()
        self.now += 899.5
        self.assertEqual(self.owner.session(token), 1)
        self.now += .5
        self.assertEqual(self.owner.session(token, touch=True), 0)
        token = self.login()
        self.now -= 1
        self.assertEqual(self.owner.session(token), 0)

    def test_explicit_activity_and_absolute_deadline(self):
        token = self.login()
        for _ in range(35):
            self.now += 800
            self.assertGreater(self.owner.session(token, touch=True), 0)
        self.now += 799
        self.assertEqual(self.owner.session(token, touch=True), 1)
        self.now += 1
        self.assertEqual(self.owner.session(token, touch=True), 0)

    def test_rotation_invalidates_existing_sessions_and_old_handler(self):
        token = self.login()
        self.now += 30
        changed = auth.build_credentials(self.username, self.password, secrets.token_bytes(20))
        replacement = auth.Auth(changed, self.db, clock=lambda: self.now)
        self.assertEqual(replacement.session(token), 0)
        self.assertIsNone(self.login())

    def test_ip_limit_and_ipv6_prefix_survive_restart(self):
        for n in range(auth.CLIENT_LIMIT):
            self.assertIsNone(self.owner.login('', '', None, f'2001:db8:0:1::{n}'))
        self.start()
        with self.assertRaises(auth.Throttled):
            self.login('2001:db8:0:1::abcd')
        self.now += auth.ATTEMPT_WINDOW
        self.assertTrue(self.login('2001:db8:0:1::abcd'))

    def test_global_limit_is_independent_of_ip_and_username(self):
        for n in range(auth.GLOBAL_LIMIT):
            self.assertIsNone(self.owner.login(str(n), '', None, f'192.0.2.{n}'))
        self.start()
        with self.assertRaises(auth.Throttled):
            self.login('2001:db8::1')
        self.now += auth.ATTEMPT_WINDOW
        self.assertTrue(self.login())


if __name__ == '__main__':
    unittest.main()
