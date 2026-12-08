"""Publish one fixed network observation for the unprivileged energy exporter."""
import json
import os
from pathlib import Path
import selectors
import stat
import subprocess
import sys
import tempfile
import time


PROBE = Path(__file__).with_name('connection_probe.py')
RESULT = Path('/run/homeenergy-health/health.json')
COMMAND = ('/usr/bin/docker', 'exec', '-i', 'homeassistant', 'python3', '-I', '-B', '-',
           '--router', '10.8.0.5', '--interface', 'wg0', '--port', '8899')
NAMES = ('vpn', 'dongle', 'collector')
STATES = ('up', 'down', 'unknown')
MAX_REPLY = 1024
TIMEOUT = 8


def bounded_output(process, deadline):
    """Limit bytes and elapsed time even if a container never finishes a line."""
    data = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise TimeoutError('Health query timed out')
            part = os.read(process.stdout.fileno(), MAX_REPLY + 1 - len(data))
            if not part:
                break
            data.extend(part)
            if len(data) > MAX_REPLY:
                raise ValueError('Health reply too large')
    if process.wait(timeout=max(0, deadline - time.monotonic())) != 0:
        raise ValueError('Health query failed')
    return data


def query():
    # Docker reads stdin from the checked file descriptor, never a request or result file.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(PROBE, flags), 'rb') as script:
        info = os.fstat(script.fileno())
        if not (stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                and 0 < info.st_size <= 65536):
            raise ValueError('Untrusted probe file')
        deadline = time.monotonic() + TIMEOUT
        with subprocess.Popen(COMMAND, stdin=script, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,
                              env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'HOME': '/'}) as process:
            try:
                return bounded_output(process, deadline)
            finally:
                if process.poll() is None:
                    process.kill()


def observation(fetch=query, clock=time.time):
    try:
        raw = fetch()
        if len(raw) > MAX_REPLY:
            raise ValueError('Health reply too large')
        checks = json.loads(raw)
        if (not isinstance(checks, dict) or set(checks) != set(NAMES)
                or any(value not in STATES for value in checks.values())):
            raise ValueError('Invalid health reply')
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        checks = dict.fromkeys(NAMES, 'unknown')
    return {'checked_at': int(clock()), 'checks': checks}


def publish(result, destination=RESULT):
    # Both files share a filesystem. Readers see either the old or the complete new sample.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='ascii', dir=destination.parent,
                                         prefix='.health-', suffix='.tmp', delete=False) as out:
            temporary = Path(out.name)
            json.dump(result, out, separators=(',', ':'), allow_nan=False)
            out.write('\n')
        temporary.chmod(0o644)
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == '__main__':
    if len(sys.argv) != 1:
        raise SystemExit('This service accepts no arguments.')
    publish(observation())
