import errno
import hashlib
import importlib.util
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('hardening', HERE / 'harden-exporter.py')
hardening = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hardening)


class ExporterActivationTests(unittest.TestCase):
    def test_smoke_uses_actual_service_identity_and_sandbox(self):
        props = hardening.smoke_properties((HERE / 'homeenergy-exporter.conf').read_text())
        self.assertIn('User=homeenergy-exporter', props)
        self.assertIn('AppArmorProfile=homeenergy-exporter', props)
        self.assertIn('InaccessiblePaths=-/run/docker.sock', props)
        self.assertIn('BindReadOnlyPaths=/home/shini/docker/homeassistant/config:/run/homeenergy-source', props)
        self.assertIn('CapabilityBoundingSet=', props)
        self.assertFalse(any(p.startswith('Exec') for p in props))
        self.assertEqual(len(props), len(set(props)))

    def test_unreviewed_start_command_in_override_stops_release(self):
        with self.assertRaises(RuntimeError):
            hardening.smoke_properties('[Service]\nExecStartPre=/unexpected\n')

    def test_activation_requires_every_check_fresh(self):
        checks = {name: dict(state='up', checked_at=1020) for name in ('vpn','dongle','collector','inverter')}
        energy = dict(status='live', updated_at=1023, health={'checks':checks})
        self.assertTrue(hardening.healthy(energy, 1000, 1026))
        checks['dongle']['checked_at'] = 999
        self.assertFalse(hardening.healthy(energy, 1000, 1026))
        checks['dongle'] = dict(state='unknown', checked_at=1025)
        self.assertFalse(hardening.healthy(energy, 1000, 1026))


@unittest.skipUnless(sys.platform.startswith('linux'), 'uses Linux directory descriptors and file metadata')
class ModuleReplacementTests(unittest.TestCase):
    original = b'original module\n'
    candidate = b'updated module\n'

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name).resolve()
        self.server = self.base / 'server'
        self.staging = self.base / 'trusted'
        self.server.mkdir()
        self.staging.mkdir(mode=0o700)
        self.module = self.server / 'connection_health.py'
        self.module.write_bytes(self.original)
        self.module.chmod(0o644)
        info = self.module.stat()
        self.owner = (info.st_uid, info.st_gid)

    def replace(self, expected, body, *, owner=None):
        with hardening.directory_fd(self.server) as parent_fd, hardening.directory_fd(self.staging) as staging_fd:
            hardening.install_checked_module(parent_fd, staging_fd, self.module.name, expected, body,
                                             owner=self.owner if owner is None else owner)

    def assert_installed(self, contents):
        self.assertEqual(self.module.read_bytes(), contents)
        info = self.module.lstat()
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual((info.st_uid, info.st_gid), self.owner)
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o644)
        self.assertEqual(info.st_nlink, 1)
        self.assertEqual(os.listxattr(self.module), [])
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_apply_and_rollback_preserve_canonical_metadata(self):
        with self.module.open('rb') as previous:
            self.replace(hashlib.sha256(self.original).hexdigest(), self.candidate)
            self.assert_installed(self.candidate)
            self.assertEqual(previous.read(), self.original)
            self.assertNotEqual(os.fstat(previous.fileno()).st_ino, self.module.stat().st_ino)
        self.replace(hashlib.sha256(self.candidate).hexdigest(), self.original)
        self.assert_installed(self.original)

    def test_wrong_owner_and_digest_preserve_original(self):
        digest = hashlib.sha256(self.original).hexdigest()
        for expected, owner in ((digest, (self.owner[0] + 1, self.owner[1])),
                                (digest, (self.owner[0], self.owner[1] + 1)),
                                ('0' * 64, self.owner)):
            with self.subTest(expected=expected, owner=owner), self.assertRaises((RuntimeError, OSError)):
                self.replace(expected, self.candidate, owner=owner)
            self.assert_installed(self.original)

    def test_unexpected_mode_preserved(self):
        self.module.chmod(0o664)
        with self.assertRaises((RuntimeError, OSError)):
            self.replace(hashlib.sha256(self.original).hexdigest(), self.candidate)
        self.assertEqual(stat.S_IMODE(self.module.stat().st_mode), 0o664)
        self.assertEqual(self.module.read_bytes(), self.original)
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_existing_hardlink_preserved(self):
        alias = self.base / 'other-name'
        os.link(self.module, alias)
        with self.assertRaises((RuntimeError, OSError)):
            self.replace(hashlib.sha256(self.original).hexdigest(), self.candidate)
        self.assertTrue(alias.samefile(self.module))
        self.assertEqual(self.module.read_bytes(), self.original)
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_file_symlink_preserved_and_target_untouched(self):
        elsewhere = self.base / 'elsewhere'
        self.module.rename(elsewhere)
        self.module.symlink_to(elsewhere)
        with self.assertRaises((RuntimeError, OSError)):
            self.replace(hashlib.sha256(self.original).hexdigest(), self.candidate)
        self.assertTrue(self.module.is_symlink())
        self.assertEqual(elsewhere.read_bytes(), self.original)
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_symlink_in_directory_ancestry_is_rejected(self):
        alias = self.base / 'alias'
        alias.symlink_to(self.server, target_is_directory=True)
        child = self.server / 'nested'
        child.mkdir()
        with self.assertRaises((RuntimeError, OSError)):
            with hardening.directory_fd(alias / child.name):
                self.fail('Opened a directory through a symlink')

    def test_extended_attribute_is_not_silently_removed(self):
        try:
            os.setxattr(self.module, 'user.test', b'synthetic')
        except OSError as err:
            if err.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
                self.skipTest('Filesystem has no user xattrs')
            raise
        with self.assertRaises((RuntimeError, OSError)):
            self.replace(hashlib.sha256(self.original).hexdigest(), self.candidate)
        self.assertEqual(os.getxattr(self.module, 'user.test'), b'synthetic')
        self.assertEqual(self.module.read_bytes(), self.original)
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_failed_rename_preserves_installed_inode_and_cleans_staging(self):
        original_inode = self.module.stat().st_ino
        with patch.object(hardening.os, 'replace', side_effect=OSError('synthetic rename failure')):
            with self.assertRaises((RuntimeError, OSError)):
                self.replace(hashlib.sha256(self.original).hexdigest(), self.candidate)
        self.assert_installed(self.original)
        self.assertEqual(self.module.stat().st_ino, original_inode)


if __name__ == '__main__':
    unittest.main()
