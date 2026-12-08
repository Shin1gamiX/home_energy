"""Local, offline regression checks for the Home Assistant privilege change."""
from contextlib import contextmanager, ExitStack
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import types
import unittest
from unittest.mock import MagicMock, patch


spec = importlib.util.spec_from_file_location('ha_hardening', Path(__file__).with_name('harden-homeassistant.py'))
ha = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ha)
ORIGINAL = b'services:\n  homeassistant:\n    privileged: true\n    restart: unless-stopped\n'
UPDATED = ORIGINAL.replace(b'    privileged: true\n', b'')
META = dict(uid=1000, gid=1000, mode=0o664)


class ComposeTests(unittest.TestCase):
    def test_exact_pinned_source_only_and_one_flag(self):
        def candidate(body):
            with patch.object(ha, 'BEFORE', hashlib.sha256(body).hexdigest()):
                return ha.candidate(body)
        self.assertEqual(candidate(ORIGINAL), UPDATED)
        self.assertEqual(candidate(ORIGINAL.replace(b'\n', b'\r\n')), UPDATED.replace(b'\n', b'\r\n'))
        with self.assertRaises(RuntimeError):
            candidate(ORIGINAL + b'    privileged: true\n')
        with self.assertRaises(RuntimeError):
            ha.candidate(ORIGINAL)

    def test_compose_targets_only_ha_without_new_images_or_builds(self):
        with patch.object(ha, 'docker') as docker, patch.object(ha, 'parent_fd'), \
                patch.object(ha, 'file_snapshot', return_value=(UPDATED, META)):
            ha.recreate(UPDATED)
        args, kwargs = docker.call_args
        self.assertIn('--no-deps', args)
        self.assertIn('--no-build', args)
        self.assertEqual(args[args.index('--pull')+1], 'never')
        self.assertEqual(args[args.index('--project-directory')+1], str(ha.PROJECT))
        self.assertEqual(args[-1], 'homeassistant')
        self.assertEqual(args[args.index('-f')+1], str(ha.COMPOSE))
        self.assertIsNone(kwargs['body'])

    def test_compose_is_not_run_if_installed_file_drifted(self):
        with patch.object(ha, 'docker') as docker, patch.object(ha, 'parent_fd'), \
                patch.object(ha, 'file_snapshot', return_value=(b'new edits', META)):
            with self.assertRaisesRegex(RuntimeError, 'differs'):
                ha.recreate(UPDATED)
        docker.assert_not_called()


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('''CREATE TABLE states_meta(metadata_id INTEGER, entity_id TEXT);
            CREATE TABLE states(metadata_id INTEGER, attributes_id INTEGER, state TEXT, last_updated_ts REAL);
            CREATE TABLE state_attributes(attributes_id INTEGER, shared_attrs TEXT);''')
        self.db.execute('INSERT INTO states_meta VALUES (0,?)', ('sensor.home_energy_flow_observations',))
        self.db.execute('INSERT INTO state_attributes VALUES (0,?)', (json.dumps({'unit_of_measurement':'W'}),))
        for i,k in enumerate(sorted(ha.SENSORS), 1):
            self.db.execute('INSERT INTO states_meta VALUES (?,?)', (i, k))
            self.db.execute("INSERT INTO states VALUES (?,0,'12',10)", (i,))

    def observed(self, stamp, skip=None, stalled=None):
        data = {k: ['12', 10, stamp if k != stalled else 72] for k in ha.SENSORS if k != skip}
        self.db.execute('INSERT INTO state_attributes VALUES (?,?)', (stamp, json.dumps({'reports': data})))
        self.db.execute("INSERT INTO states VALUES (0,?,'1',?)", (stamp, stamp))

    def test_steady_readings_are_valid_if_all_seven_reports_advance(self):
        self.observed(72)
        self.observed(98)
        self.assertTrue(ha.valid_reports(self.db, 70, 100))
        self.assertFalse(ha.valid_reports(self.db, 75, 100))

    def test_missing_and_stalled_sources_fail_readiness(self):
        source = min(ha.SENSORS)
        self.observed(72)
        self.observed(90, skip=source)
        self.observed(98, stalled=source)
        self.assertFalse(ha.valid_reports(self.db, 70, 100))


class ReadinessTests(unittest.TestCase):
    def test_all_four_health_states_must_postdate_the_cutover(self):
        checks = {name: dict(state='up', checked_at=1020) for name in ('vpn','dongle','collector','inverter')}
        energy = {'health': {'checks': checks}}
        self.assertTrue(ha.fresh_health(energy, 1000, 1026))
        checks['dongle']['checked_at'] = 999
        self.assertFalse(ha.fresh_health(energy, 1000, 1026))
        checks['dongle'].update(checked_at=1024, state='unknown')
        self.assertFalse(ha.fresh_health(energy, 1000, 1026))

    def test_ui_failure_then_stale_recording_then_recovery(self):
        broken, rejected, stale, ready = [MagicMock() for _ in range(4)]
        broken.request.side_effect = ha.http.client.RemoteDisconnected()
        for connection, status in ((rejected, 503), (stale, 200), (ready, 200)):
            connection.getresponse.return_value.__enter__.return_value.status = status
        with patch.object(ha.http.client, 'HTTPConnection', side_effect=[broken, rejected, stale, ready]) as make, \
                patch.object(ha, 'as_owner', side_effect=[False, True]) as recording, \
                patch.object(ha.time, 'sleep') as sleep:
            ha.wait_ready(123, 75)
        self.assertEqual(make.call_count, 4)
        make.assert_called_with('127.0.0.1', 8123, timeout=4)
        for connection in (broken, rejected, stale, ready):
            connection.request.assert_called_once_with('GET', '/')
            connection.close.assert_called_once_with()
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(recording.call_count, 2)
        recording.assert_called_with(ha.check_recording, 123)

    def test_ui_timeout_closes_connection_without_checking_recording(self):
        with patch.object(ha.http.client, 'HTTPConnection') as make, patch.object(ha, 'as_owner') as recording:
            make.return_value.request.side_effect = TimeoutError()
            with self.assertRaisesRegex(RuntimeError, 'Timed out'):
                ha.wait_ready(123, 0)
            make.return_value.close.assert_called_once_with()
            recording.assert_not_called()


class TransactionTests(unittest.TestCase):
    def test_failed_activation_restores_and_propagates_error(self):
        @contextmanager
        def directory(_):
            yield 37
        original_info = dict(id='first', image='pinned')
        account = types.SimpleNamespace(pw_uid=1000, pw_gid=1000)
        identity = types.SimpleNamespace(getpwnam=lambda _: account)
        with ExitStack() as stack:
            stack.enter_context(patch.dict(sys.modules, {'pwd': identity}))
            def mock(name, **kwargs):
                return stack.enter_context(patch.object(ha, name, **kwargs))
            mock('parent_fd', new=directory)
            mock('file_snapshot', return_value=(ORIGINAL, META))
            mock('candidate', return_value=UPDATED)
            mock('siblings', return_value=['wg', 'proxy'])
            mock('container', return_value=original_info)
            mock('verify_container')
            mock('docker', return_value='name=seccomp,profile=builtin name=apparmor')
            mock('compose_action', side_effect=['homeassistant', ha.IMAGE])
            mock('wait_ready')
            mock('backup', return_value=Path('private-backup'))
            mock('as_owner', return_value=True)
            mock('recreate', side_effect=RuntimeError('container unavailable'))
            restore = mock('restore')
            with self.assertRaisesRegex(RuntimeError, 'container unavailable'):
                ha.apply()
            restore.assert_called_once_with(Path('private-backup'))

    def test_rollback_refuses_to_overwrite_unrelated_changes(self):
        @contextmanager
        def directory(_):
            yield 37
        with patch.object(ha, 'load_backup', return_value=(ORIGINAL, UPDATED, {'file':META})), \
                patch.object(ha, 'parent_fd', directory), \
                patch.object(ha, 'file_snapshot', return_value=(b'changed again', META)), \
                patch.object(ha, 'as_owner') as replace, patch.object(ha, 'recreate') as recreate:
            with self.assertRaisesRegex(RuntimeError, 'drift'):
                ha.restore(Path('private-backup'))
            replace.assert_not_called()
            recreate.assert_not_called()

    def test_rollback_restores_previous_container_and_verifies_recording(self):
        with patch.object(ha, 'load_backup', return_value=(ORIGINAL, UPDATED, {'file':META, 'image':'pinned'})), \
                patch.object(ha, 'parent_fd'), patch.object(ha, 'file_snapshot', return_value=(UPDATED,META)), \
                patch.object(ha, 'siblings', return_value=['wg', 'proxy']), patch.object(ha, 'container'), \
                patch.object(ha, 'as_owner', return_value=True) as replace, \
                patch.object(ha, 'verify_container', side_effect=[RuntimeError('container absent'), None]), \
                patch.object(ha, 'recreate') as recreate, patch.object(ha, 'wait_ready') as wait:
            ha.restore(Path('private-backup'))
            replace.assert_called_once_with(ha.replace_compose, UPDATED, ORIGINAL, META)
            recreate.assert_called_once_with(ORIGINAL)
            wait.assert_called_once()


if __name__ == '__main__':
    unittest.main()
