"""Local tests only. Never invoke Docker or reach a real router."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch


path = Path(__file__).with_name('homeenergy-health-probe.py')
spec = importlib.util.spec_from_file_location('health_probe', path)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
STATES = {'vpn': 'up', 'dongle': 'down', 'collector': 'up'}
UNKNOWN = dict.fromkeys(STATES, 'unknown')


class ObservationTests(unittest.TestCase):
    def test_fixed_query_and_timestamp(self):
        self.assertEqual(probe.COMMAND, ('/usr/bin/docker', 'exec', '-i', 'homeassistant',
                         'python3', '-I', '-B', '-', '--router', '10.8.0.5',
                         '--interface', 'wg0', '--port', '8899'))
        result = probe.observation(lambda: json.dumps(STATES).encode(), lambda: 1700000000)
        self.assertEqual(result, {'checked_at': 1700000000, 'checks': STATES})

    def test_probe_errors_and_malformed_replies_become_unknown(self):
        attempts = [Mock(side_effect=TimeoutError()), Mock(side_effect=PermissionError()),
                    Mock(side_effect=subprocess.TimeoutExpired('fixture', 1))]
        for value in (b'', b'{}', b'[]', b'{' * 1000, b'x' * (probe.MAX_REPLY + 1),
                      json.dumps({**STATES, 'extra': 'private'}).encode(),
                      json.dumps({**STATES, 'vpn': 'unrecognized'}).encode()):
            attempts.append(Mock(return_value=value))
        for fetch in attempts:
            with self.subTest(fetch=fetch):
                self.assertEqual(probe.observation(fetch, lambda: 100),
                                 {'checked_at': 100, 'checks': UNKNOWN})

    def test_atomic_replacement_and_cleanup_after_failed_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'health.json'
            sample = probe.observation(lambda: json.dumps(STATES).encode(), lambda: 100)
            probe.publish(sample, target)
            original = target.read_bytes()
            self.assertEqual(json.loads(original), sample)
            if os.name == 'posix':
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
            with patch.object(probe.os, 'replace', side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    probe.publish({'checked_at': 101, 'checks': UNKNOWN}, target)
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(list(root.iterdir()), [target])
            probe.publish({'checked_at': 101, 'checks': UNKNOWN}, target)
            self.assertEqual(json.loads(target.read_bytes())['checks'], UNKNOWN)


@unittest.skipUnless(os.name == 'posix', 'selector on a subprocess pipe requires POSIX')
class OutputLimitsTests(unittest.TestCase):
    def capture(self, code, timeout):
        with subprocess.Popen([sys.executable, '-I', '-B', '-c', code],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
            try:
                return probe.bounded_output(child, time.monotonic() + timeout)
            finally:
                if child.poll() is None:
                    child.kill()

    def test_small_response_and_nonzero_exit(self):
        self.assertEqual(self.capture('print("small")', 3), b'small\n')
        with self.assertRaises(ValueError):
            self.capture('raise SystemExit(2)', 3)

    def test_oversized_and_silent_workers_are_bounded(self):
        with self.assertRaises(ValueError):
            self.capture('print("x" * 2048)', 3)
        with self.assertRaises(TimeoutError):
            self.capture('import time; time.sleep(20)', 0.1)


if __name__ == '__main__':
    unittest.main()
