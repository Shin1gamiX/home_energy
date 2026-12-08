"""Recreate only the reviewed Home Assistant container with Docker's default isolation."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import sqlite3
import stat
import subprocess
import sys
import time


PROJECT = Path('/home/shini/docker/homeassistant')
COMPOSE = PROJECT / 'docker-compose.yml'
STORE = Path('/var/lib/homeenergy-hardening/backups')
RUNTIME = Path('/var/www/homeenergy/runtime')
BEFORE = 'acf22737ccb121e7c88551c68675a882627b0fba9f57f59f41fb659d61767736'
IMAGE = ('ghcr.io/home-assistant/home-assistant:2026.11.1@sha256:'
         '6785d1eca68747a524c156faae1b139ed415c07357386ae6fe17291986e59e82')
USER = 'shini'
SERVICE = 'homeassistant'
NETWORK = 'wg-easy'
PROXY = 'zabbix-proxy-wireguard'
PREFIX = 'sensor.anenji_anj_11kw_48v_wifi_p_'
PV_PREFIX = 'sensor.living_room_anenji_anj_11kw_48v_wifi_p_'
SENSORS = {PREFIX + s for s in ('grid_power', 'inverter_power', 'load_power', 'battery_power', 'pv_power')}
SENSORS.update(PV_PREFIX + s for s in ('pv1_power', 'pv2_power'))


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def candidate(original):
    require(hashlib.sha256(original).hexdigest() == BEFORE, 'The reviewed Compose file has changed')
    pattern = rb'(?m)^    privileged: true\r?\n'
    require(len(re.findall(pattern, original)) == 1, 'Expected one service-level privileged flag')
    return re.sub(pattern, b'', original)


@contextmanager
def parent_fd(path):
    """Keep the original directory open; never follow links in its path."""
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parent.parts[1:]:
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


def file_snapshot(directory):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(COMPOSE.name, flags, dir_fd=directory), 'rb') as f:
        st = os.fstat(f.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= 65536,
                'Unexpected Compose file type, links or size')
        return f.read(65537), dict(mode=stat.S_IMODE(st.st_mode), uid=st.st_uid, gid=st.st_gid)


def as_owner(operation, *args):
    """Process the account's writable files/databases without inherited root or Docker privileges."""
    import pwd
    account = pwd.getpwnam(USER)
    pid = os.fork()
    if pid == 0:
        try:
            os.setgroups([])
            os.setgid(account.pw_gid)
            os.setuid(account.pw_uid)
            operation(*args)
        except BaseException:
            os._exit(1)
        os._exit(0)
    return os.waitpid(pid, 0)[1] == 0


def replace_compose(expected, replacement, meta):
    with parent_fd(COMPOSE) as directory:
        require(file_snapshot(directory) == (expected, meta), 'Compose source changed during operation')
        name = '.homeenergy-hardening-' + secrets.token_hex(12)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(name, flags, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(replacement)
                f.flush()
                st = os.fstat(f.fileno())
                require(st.st_uid == meta['uid'], 'Unexpected Compose owner')
                if st.st_gid != meta['gid']:
                    os.fchown(f.fileno(), -1, meta['gid'])
                os.fchmod(f.fileno(), meta['mode'])
                os.fsync(f.fileno())
            require(file_snapshot(directory) == (expected, meta), 'Compose source changed before replacement')
            os.replace(name, COMPOSE.name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
            require(file_snapshot(directory) == (replacement, meta), 'Installed Compose verification failed')
        finally:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass


def docker(*args, body=None, timeout=30):
    # Docker is already delegated to this administrator; never run its CLI/plugins as root.
    cmd = ['/usr/sbin/runuser', '-u', USER, '--', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin',
           'HOME=/nonexistent', '/usr/bin/docker', '--config', '/etc/docker',
           '--host', 'unix:///var/run/docker.sock', *args]
    r = subprocess.run(cmd, input=body, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       cwd='/', timeout=timeout, check=False)
    require(r.returncode == 0, 'Docker operation failed (' + args[0] + ')')
    return r.stdout.decode().strip()


def compose_action(body, *args, installed=False):
    # Render a candidate from immutable bytes. Recreate from the normal project path
    # to retain Compose's management labels and the operator's usual update workflow.
    return docker('compose', '--project-name', SERVICE, '--project-directory', str(PROJECT),
                  '--env-file', '/dev/null', '-f', str(COMPOSE) if installed else '-', *args,
                  body=None if installed else body, timeout=180)


def recreate(body):
    with parent_fd(COMPOSE) as directory:
        require(file_snapshot(directory)[0] == body, 'Installed Compose differs before recreation')
    compose_action(body, 'up', '--detach', '--force-recreate', '--no-deps', '--no-build',
                   '--pull', 'never', SERVICE, installed=True)
    with parent_fd(COMPOSE) as directory:
        require(file_snapshot(directory)[0] == body, 'Installed Compose changed during recreation')


def siblings():
    fmt = '{{.Id}} {{.State.Running}} {{.State.StartedAt}}'
    values = docker('inspect', '--format', fmt, NETWORK, PROXY).splitlines()
    require(len(values) == 2 and all(re.fullmatch(r'[0-9a-f]{64} true \S+', v) for v in values),
            'WireGuard and its monitoring proxy must both be running')
    return values


def container():
    # Select fields at the daemon/CLI boundary. Never collect the container environment.
    fields = {'id': '.Id', 'image': '.Image', 'ref': '.Config.Image', 'running': '.State.Running',
              'pid': '.State.Pid', 'network': '.HostConfig.NetworkMode',
              'privileged': '.HostConfig.Privileged', 'apparmor': '.AppArmorProfile',
              'mounts': '.Mounts', 'added_caps': '.HostConfig.CapAdd',
              'restart': '.HostConfig.RestartPolicy.Name',
              'service': '(index .Config.Labels "com.docker.compose.service")',
              'project': '(index .Config.Labels "com.docker.compose.project")'}
    fmt = '{' + ','.join('"' + k + '":{{json ' + v + '}}' for k, v in fields.items()) + '}'
    return json.loads(docker('inspect', '--format', fmt, SERVICE))


def verify_container(info, old_image, peers, privileged):
    require(info['running'] and info['ref'] == IMAGE and info['image'] == old_image,
            'Home Assistant image or running state differs')
    require(info['privileged'] is privileged and not info['added_caps'], 'Unexpected HA privilege setting')
    require(info['network'] in ('container:' + peers[0].split()[0], 'container:' + NETWORK)
            and info['project'] == info['service'] == SERVICE and info['restart'] == 'unless-stopped',
            'Home Assistant Compose or WireGuard configuration differs')
    mounts = {(m['Source'], m['Destination'], m['RW'], m['Type']) for m in info['mounts']}
    require(mounts == {(str(PROJECT / 'config'), '/config', True, 'bind'),
                       ('/etc/localtime', '/etc/localtime', False, 'bind')}, 'Home Assistant mounts differ')
    if not privileged:
        require(info['apparmor'] == 'docker-default', 'Default AppArmor profile is not active')
        s = Path('/proc', str(int(info['pid'])), 'status').read_text()
        require(re.search(r'^Seccomp:\s+2$', s, re.M), 'Default seccomp filter is not active')
        bound = re.search(r'^CapBnd:\s+([0-9a-f]+)$', s, re.M)
        require(bound and not int(bound[1], 16) & ((1 << 21) | (1 << 12)),
                'Unexpected SYS_ADMIN or NET_ADMIN capability')


def read_db(path):
    if path.with_name(path.name + '-wal').exists():
        require(path.with_name(path.name + '-shm').is_file(), 'Waiting for SQLite WAL shared-memory file')
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)
    db.execute('PRAGMA query_only=ON')
    return closing(db)


def valid_reports(db, since, now):
    rows = db.execute("""SELECT s.last_updated_ts,a.shared_attrs FROM states s
        JOIN state_attributes a ON a.attributes_id=s.attributes_id
        WHERE s.metadata_id=(SELECT metadata_id FROM states_meta WHERE entity_id=?)
        AND s.state='1' AND s.last_updated_ts BETWEEN ? AND ?
        ORDER BY s.last_updated_ts DESC LIMIT 4""",
        ('sensor.home_energy_flow_observations', max(since, now-90), now+2))
    samples = []
    for sampled, encoded in rows:
        attrs = json.loads(encoded)
        reports = attrs.get('reports')
        if attrs.get('restored') or not isinstance(reports, dict) or set(reports) != SENSORS:
            continue
        stamps = {}
        for key in SENSORS:
            item = reports[key]
            if not isinstance(item, list) or len(item) != 3:
                break
            value, updated, reported = item
            if (not isinstance(value, str) or type(updated) not in (int, float)
                    or type(reported) not in (int, float) or not 0 < updated <= reported <= sampled + .000001
                    or reported < max(since, now-90)):
                break
            try:
                if not math.isfinite(float(value)):
                    break
            except ValueError:
                break
            row = db.execute("""SELECT a.shared_attrs FROM states s JOIN state_attributes a
                ON a.attributes_id=s.attributes_id WHERE s.metadata_id=(
                SELECT metadata_id FROM states_meta WHERE entity_id=?) AND s.state=?
                AND s.last_updated_ts BETWEEN ? AND ? LIMIT 1""", (key, value, updated-.000001, updated+.000001)).fetchone()
            metadata = json.loads(row[0]) if row else {}
            if metadata.get('restored') or metadata.get('unit_of_measurement') != 'W':
                break
            stamps[key] = reported
        if len(stamps) == len(SENSORS):
            if any(all(newer[k] > stamps[k] for k in SENSORS) for newer in samples):
                return True
            samples.append(stamps)
    return False


def fresh_health(energy, since, now):
    checks = energy.get('health', {}).get('checks', {})
    if set(checks) != {'vpn', 'dongle', 'collector', 'inverter'}:
        return False
    for check in checks.values():
        stamp = check.get('checked_at')
        if (check.get('state') != 'up' or type(stamp) not in (int, float)
                or not max(since, now - 90) <= stamp <= now + 2):
            return False
    return True


def check_recording(since):
    now = time.time()
    with read_db(PROJECT / 'config/home-assistant_v2.db') as db:
        require(valid_reports(db, since, now), 'Waiting for advancing per-sensor reports')
    with read_db(RUNTIME / 'history.sqlite3') as db:
        stamp = db.execute("SELECT value FROM metadata WHERE key='last_report'").fetchone()
        require(stamp and max(since, now-90) <= stamp[0] <= now+2, 'Waiting for History recording')
        minute = int(stamp[0] // 60) * 60
        require(minute > since and db.execute(
            "SELECT 1 FROM readings WHERE minute=? AND metric='load' AND count>0 LIMIT 1", (minute,)
        ).fetchone(), 'Waiting for a new recorded minute')
    with (RUNTIME / 'energy.json').open('rb') as src:
        energy = json.loads(src.read(131073))
    require(energy['status'] in ('live', 'partial') and max(since, now-90) <= energy['updated_at'] <= now+2,
            'Waiting for current exporter telemetry')
    require(fresh_health(energy, since, now), 'Waiting for fresh VPN, dongle, collector and inverter health')


def wait_ready(since, timeout):
    deadline = time.monotonic() + timeout
    while True:
        connection = http.client.HTTPConnection('127.0.0.1', 8123, timeout=4)
        try:
            connection.request('GET', '/')
            with connection.getresponse() as response:
                ui_ready = response.status == 200
        except (OSError, http.client.HTTPException):
            ui_ready = False
        finally:
            connection.close()
        if ui_ready and as_owner(check_recording, since):
            return
        require(time.monotonic() < deadline, 'Timed out waiting for UI, seven sensors, History or connection health')
        time.sleep(4)


def private_directory(path):
    statbuf = path.lstat()
    require(stat.S_ISDIR(statbuf.st_mode) and statbuf.st_uid == 0 and not statbuf.st_mode & 0o022,
            'Unsafe root-owned directory')


def load_backup(directory):
    require(directory.parent == STORE and re.fullmatch(r'\d{8}T\d{12}Z-ha', directory.name),
            'Expected an exact Home Assistant backup path')
    private_directory(directory)
    require(not directory.stat().st_mode & 0o077, 'Backup must be private')
    for name in ('compose.original', 'metadata.json'):
        s = (directory / name).lstat()
        require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o077 and s.st_nlink == 1
                and s.st_size <= 65536, 'Unsafe backup file')
    original = (directory / 'compose.original').read_bytes()
    updated = candidate(original)
    meta = json.loads((directory / 'metadata.json').read_text())
    return original, updated, meta


def backup(original, meta, image):
    path = STORE / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ-ha')
    path.mkdir(mode=0o700)
    for name, body in [('compose.original', original),
                       ('metadata.json', json.dumps(dict(file=meta, image=image)).encode())]:
        with (path / name).open('xb') as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
    load_backup(path)
    for directory in (path, STORE):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    print('Home Assistant rollback backup:', path, flush=True)
    return path


def restore(path):
    original, updated, meta = load_backup(path)
    with parent_fd(COMPOSE) as directory:
        current, file_meta = file_snapshot(directory)
    require(current in (original, updated) and file_meta == meta['file'],
            'Compose drift detected; refusing to overwrite further changes')
    peers = siblings()
    if current == updated:
        require(as_owner(replace_compose, updated, original, file_meta), 'Failed to restore original Compose')
    try:
        verify_container(container(), meta['image'], peers, privileged=True)
    except (RuntimeError, subprocess.TimeoutExpired):
        started = time.time()
        recreate(original)
    else:
        started = time.time() - 90
    verify_container(container(), meta['image'], peers, privileged=True)
    wait_ready(started, 360)
    require(siblings() == peers, 'WireGuard or Zabbix changed during rollback')
    print('Original Compose, Home Assistant and fresh recording verified.', flush=True)


def apply():
    import pwd
    with parent_fd(COMPOSE) as directory:
        original, meta = file_snapshot(directory)
    account = pwd.getpwnam(USER)
    require(meta == dict(mode=0o664, uid=account.pw_uid, gid=account.pw_gid), 'Unexpected Compose owner/mode')
    updated = candidate(original)
    peers = siblings()
    old = container()
    verify_container(old, old['image'], peers, privileged=True)
    security = docker('info', '--format', '{{json .SecurityOptions}}')
    require('name=seccomp,profile=builtin' in security and 'name=apparmor' in security,
            'Docker default security profiles unavailable')
    require(compose_action(updated, 'config', '--services') == SERVICE and
            compose_action(updated, 'config', '--images') == IMAGE, 'Candidate service/image differs')
    wait_ready(time.time() - 90, 75)
    path = backup(original, meta, old['image'])
    try:
        require(as_owner(replace_compose, original, updated, meta), 'Failed to install reviewed Compose')
        started = time.time()
        recreate(updated)
        new = container()
        verify_container(new, old['image'], peers, privileged=False)
        require(new['id'] != old['id'], 'Expected Home Assistant container recreation')
        wait_ready(started, 360)
        require(siblings() == peers, 'WireGuard or Zabbix changed during activation')
        verify_container(container(), old['image'], peers, privileged=False)
    except BaseException:
        print('Activation did not verify; restoring from', path, flush=True)
        restore(path)
        raise
    print('Home Assistant default isolation, UI, seven advancing sensors and History verified.', flush=True)


def main():
    import fcntl
    options = argparse.ArgumentParser(description=__doc__)
    group = options.add_mutually_exclusive_group(required=True)
    group.add_argument('--apply', action='store_true')
    group.add_argument('--rollback', type=Path)
    args = options.parse_args()
    require(os.geteuid() == 0 and sys.flags.isolated and sys.dont_write_bytecode,
            'Run the independently verified root-owned helper with sudo /usr/bin/python3 -I -B')
    source = Path(__file__).absolute()
    for parent in source.parents:
        private_directory(parent)
    st = source.lstat()
    require(st.st_uid == 0 and stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and not st.st_mode & 0o022,
            'Helper must be root-owned and protected')
    os.umask(0o077)
    private_directory(Path('/var/lib'))
    for path in (STORE.parent, STORE):
        path.mkdir(mode=0o700, exist_ok=True)
        private_directory(path)
    fd = os.open(STORE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def terminate(_signal, _frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, terminate)
        if args.rollback:
            restore(args.rollback)
        else:
            apply()
    finally:
        os.close(fd)


if __name__ == '__main__':
    main()
