"""Verify the shipped Management release and rollback using in-memory files only."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock, patch


SOURCE = Path(__file__).resolve().parents[1] / 'deploy' / 'activate-management-readonly.py'


class ReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        body = runpy.run_path(str(SOURCE))['build']()
        cls.release = {'__name__': 'release_test'}
        exec(compile(body, 'release.py', 'exec'), cls.release)

    def setUp(self):
        r = self.release
        self.data = r['files']()
        self.unit, self.nginx = r['UNIT'], r['NGINX']
        self.originals = {p: self.data[p.name] for p in r['EDIT_PATHS']
                          if p not in (self.unit, self.nginx)}
        self.originals[self.unit] = r['unit_file'](self.data[r['EXAMPLES'][1]])
        self.originals[self.nginx] = (
            b'    location ~ ^/api/management/(session|login|logout|activity)$ {\n    }\n'
            b'    location = /api/management/save { access_log off; return 403; }\n')
        self.hashes = {p.name: r['sha'](body) for p, body in self.originals.items()}
        changes = patch.dict(r, READ_ONLY=self.hashes)
        changes.start()
        self.addCleanup(changes.stop)

    def test_release_excludes_preview_and_credentials(self):
        self.assertEqual(len(self.data), 14)
        self.assertFalse(any(name.startswith(('test_', 'preview_')) or
                             name.endswith(('.token', '.json', '.sqlite3')) for name in self.data))
        self.assertNotIn(b'management-demo.js', self.data['management.html'])
        self.assertNotIn(b'--enable-writes', self.originals[self.unit])

    def test_only_serve_gains_write_flag_and_save_goes_through_api(self):
        output = self.release['edit_plan'](self.data, self.originals)
        self.assertEqual(output[self.unit].count(b'--enable-writes'), 1)
        self.assertIn(b'management_control.py check\n', output[self.unit])
        self.assertIn(b'home.shin1gamix.gr --enable-writes\n', output[self.unit])
        self.assertEqual(output[self.nginx],
                         b'    location ~ ^/api/management/(session|login|logout|activity|save)$ {\n    }\n')
        self.assertFalse(any(path.name in self.release['SHARED'] for path in output))

    def test_unknown_or_already_enabled_baseline_is_refused(self):
        for path in self.originals:
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                self.release['edit_plan'](self.data, self.originals | {path: b'unknown'})
        active = self.release['edit_plan'](self.data, self.originals)
        with self.assertRaises(RuntimeError):
            self.release['edit_plan'](self.data, active)

    def test_failed_public_check_restores_read_only_before_returning(self):
        r = self.release
        backup = r['BACKUPS'] / '20261217T121212Z-management-edit-fixture'
        original = self.originals
        original[r['CODE'] / 'management_ha.py'] = b'old adapter'
        self.hashes['management_ha.py'] = r['sha'](b'old adapter')
        target = r['edit_plan'](self.data, original)
        disk = original.copy()
        commands = []

        def verify_web(*args, **kwargs):
            self.assertEqual({p: disk[p] for p in target}, target)
            raise RuntimeError('simulated outage')

        audit = {'services': lambda: 'running', 'HOSTS': ('example.invalid',),
                 'origin': lambda host, route: (403 if disk[self.nginx] == original[self.nginx] else 404,)}
        with patch.dict(r, check_edit=lambda *_: (original, target, 'feed'), trusted=Mock(),
                        verify_service=Mock(), verify_web=verify_web, read=disk.__getitem__,
                        exclusive=disk.__setitem__, replace=lambda p, b, m: disk.__setitem__(p, b),
                        run=lambda *cmd: commands.append(cmd), http_status=Mock()), \
                patch.object(r['tempfile'], 'mkdtemp', return_value=str(backup)):
            with self.assertRaisesRegex(RuntimeError, 'simulated outage'):
                r['enable_edit'](self.data, audit)
        self.assertEqual({p: disk[p] for p in original}, original)
        self.assertEqual({p: disk[backup / p.name] for p in original}, original)
        self.assertIn((r['SYSTEMCTL'], 'stop', r['SERVICE']), commands)
        self.assertEqual(commands[-1], (r['SYSTEMCTL'], 'restart', r['SERVICE']))


if __name__ == '__main__':
    unittest.main()
