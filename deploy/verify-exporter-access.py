"""Verify the exporter's production identity and filesystem access without recording."""
from contextlib import closing
import json
import os
from pathlib import Path
import pwd
import sqlite3
import stat
import sys
import time


SOURCE = Path('/run/homeenergy-source')
DATABASE = SOURCE / 'home-assistant_v2.db'
RESULT = Path('/run/homeenergy-health/health.json')
RUNTIME = Path('/var/www/homeenergy/runtime')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify_confinement():
    account = pwd.getpwnam('homeenergy-exporter')
    require(os.geteuid() == account.pw_uid and os.getegid() == account.pw_gid
            and set(os.getgroups()) <= {account.pw_gid}, 'Unexpected service identity or groups')
    label = Path('/proc/self/attr/current').read_text().strip()
    require(label == 'homeenergy-exporter (enforce)', 'Exporter AppArmor profile is not enforcing')
    mounts = (line.split() for line in Path('/proc/self/mountinfo').read_text().splitlines())
    require(any(row[4] == str(SOURCE) and 'ro' in row[5].split(',') for row in mounts),
            'Recorder directory does not have a read-only mount')
    require(not os.access('/run/docker.sock', os.W_OK), 'Unexpected Docker socket write access')


def expect_private(path, *, optional=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except PermissionError:
        return
    except FileNotFoundError:
        if optional:
            return
        raise
    # Close without reading or listing any contents, even if a policy is wrong.
    os.close(fd)
    raise RuntimeError('Unexpected read access to a private Home Assistant path')


def verify_source():
    expect_private(SOURCE / '.storage')
    expect_private(SOURCE / 'secrets.yaml', optional=True)
    with closing(sqlite3.connect(DATABASE.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        db.execute('PRAGMA query_only=ON')
        found = db.execute("SELECT COUNT(*) FROM sqlite_schema WHERE type='table' AND "
                           "name IN ('states_meta', 'states', 'state_attributes')").fetchone()[0]
        require(found == 3, 'Required Recorder tables are unavailable')
        require(db.execute('SELECT 1 FROM states_meta WHERE entity_id=? LIMIT 1',
                           ('sensor.home_energy_flow_observations',)).fetchone() is not None,
                'Expected Home Energy Recorder entity missing')


def verify_health():
    fd = os.open(RESULT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == pwd.getpwnam('homeenergy-health').pw_uid
                and not info.st_mode & 0o022 and 0 < info.st_size <= 1024, 'Invalid health file metadata')
        data = os.read(fd, 1025)
        require(len(data) <= 1024, 'Health file too large')
    finally:
        os.close(fd)
    result = json.loads(data)
    require(isinstance(result, dict) and set(result) == {'checked_at', 'checks'}, 'Invalid health file fields')
    timestamp = result['checked_at']
    now = time.time()
    require(type(timestamp) in (float, int) and now - 90 <= timestamp <= now, 'Health sample is not fresh')
    checks = result['checks']
    require(isinstance(checks, dict) and set(checks) == {'vpn', 'dongle', 'collector'}
            and all(value in ('up', 'down', 'unknown') for value in checks.values()), 'Invalid health checks')
    require(not os.access(RESULT, os.W_OK) and not os.access(RESULT.parent, os.W_OK),
            'Exporter has write access to health producer output')
    return checks


def verify_output():
    for path in (RUNTIME, RUNTIME / 'history'):
        require(os.access(path, os.W_OK | os.X_OK), 'Exporter lacks directory writer access')
    # Open an existing file without creation, truncation or database operations.
    # This exercises actual read/write DAC and AppArmor without writing a byte.
    with (RUNTIME / 'history.sqlite3').open('r+b') as db:
        require(db.read(16) == b'SQLite format 3\0', 'History database header unavailable')
    with (RUNTIME / 'history/index.json').open('rb'):
        pass


if __name__ == '__main__':
    require(sys.argv[1:] in ([], ['--confinement']), 'Unexpected verifier arguments')
    verify_confinement()
    if len(sys.argv) == 1:
        verify_source()
        checks = verify_health()
        verify_output()
        print('Exporter access verified; read-only Recorder, private files denied, History writable and '
              f'health input fresh (VPN={checks["vpn"]}, dongle={checks["dongle"]}, '
              f'collector={checks["collector"]}).')
