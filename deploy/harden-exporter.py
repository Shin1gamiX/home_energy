"""Move the production exporter to a dedicated account, preserving recording.

Run only from the independently verified root-owned release. The root-owned
health module is prepared in private staging and renamed over its checked
directory entry. Changes to live data permissions run as the project owner.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo


ROOT = Path('/var/lib/homeenergy-hardening')
RELEASE = Path(__file__).resolve().parent
BACKUPS = ROOT / 'backups'
SERVICES = ROOT / 'services'
SYSTEM = Path('/etc/systemd/system')
UNIT = 'homeenergy.service'
TIMER = 'homeenergy-fixed-health.timer'
PROBE = 'homeenergy-fixed-health.service'
PROFILE = Path('/etc/apparmor.d/homeenergy-exporter')
DROP = SYSTEM / 'homeenergy.service.d/60-exporter-identity.conf'
WEB = Path('/var/www/homeenergy')
MODULE = WEB / 'server/connection_health.py'
RUNTIME = WEB / 'runtime'
HISTORY = RUNTIME / 'history'
DB = RUNTIME / 'history.sqlite3'
FEED = Path('/var/lib/homeenergy-reports/public/index.json')
EXPORTER = 'homeenergy-exporter'
HELPER = 'homeenergy-health'
ORIGINAL = {
    MODULE: '64d073363afcc9227e68dd57700e8ee62be11371fc5a262efb026669076f1758',
    WEB / 'server/connection_probe.py': '46a54301cd3f7a62f0beb9333bdeeb056f226a251c56b5895f937a31c389b655',
    WEB / 'server/export_energy.py': 'faa7f1e29c2c3264816c6df014cf5a1764224145e993827845d736d23c75fb75',
    SYSTEM / UNIT: '9e6f2993808b9b23b8bf28393fc23157bb5cee2d8cdca851ed933a8fb437b4a1',
    SYSTEM / 'homeenergy.service.d/30-connection-health.conf': '8a2395da52a90086a71eebca48f40f3181ebe959596433eb1059c558e8650b71',
}
FILES = {
    SERVICES / 'homeenergy-health-probe.py': 'homeenergy-health-probe.py',
    SERVICES / 'verify-exporter-access.py': 'verify-exporter-access.py',
    SERVICES / 'connection_probe.py': 'connection_probe.py',
    PROFILE: 'homeenergy-exporter.apparmor',
    SYSTEM / PROBE: PROBE, SYSTEM / TIMER: TIMER, DROP: 'homeenergy-exporter.conf',
}
WRITER_PATHS = (RUNTIME, HISTORY, DB)
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'}


def require(value, message):
    if not value:
        raise RuntimeError(message)


def call(args, *, data=None, timeout=30, owner=False):
    command = [str(x) for x in args]
    if owner:
        command = ['/usr/sbin/runuser', '-u', 'shini', '--', *command]
    result = subprocess.run(command, input=data, capture_output=True, timeout=timeout, env=ENV)
    if result.returncode:
        raise RuntimeError(f'{Path(str(args[0])).name} {str(args[1]) if len(args)>1 else ""} failed ({result.returncode})')
    return result.stdout


def digest(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        require(stat.S_ISREG(os.fstat(fd).st_mode), f'Expected regular file: {path}')
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def trusted(path):
    require(path.is_absolute() and path.resolve(strict=True) == path, f'Unexpected path: {path}')
    for entry in (path, *path.parents):
        info = entry.stat()
        require(info.st_uid == 0 and not info.st_mode & 0o022, f'Not root-controlled: {entry}')


def secure_directory(path, mode):
    trusted(path.parent)
    path.mkdir(mode=mode, exist_ok=True)
    trusted(path)
    require(path.is_dir() and stat.S_IMODE(path.stat().st_mode) == mode, f'Unexpected permissions: {path}')


def install_new(path, body):
    trusted(path.parent)
    with path.open('xb') as stream:
        stream.write(body)
        os.fchmod(stream.fileno(), 0o644)


@contextmanager
def directory_fd(path):
    """Keep the directory identity pinned even if an ancestor is renamed."""
    require(path.is_absolute() and '..' not in path.parts, 'Expected an absolute directory path')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open('/', flags)
    try:
        for component in path.parts[1:]:
            next_directory = os.open(component, flags, dir_fd=directory)
            os.close(directory)
            directory = next_directory
        yield directory
    finally:
        os.close(directory)


def checked_module(directory, name, expected, owner=(0, 0)):
    require(name == MODULE.name, 'Unexpected module name')
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    with os.fdopen(fd, 'rb') as src:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'Expected a single-link regular health module')
        require((info.st_uid, info.st_gid) == owner and stat.S_IMODE(info.st_mode) == 0o644,
                'Unexpected health module owner, group or mode')
        require(not os.listxattr(fd), 'Health module has unreviewed ACLs or extended attributes')
        require(hashlib.file_digest(src, 'sha256').hexdigest() == expected, 'Health module content has changed')
        return info


def install_checked_module(parent_fd, staging_fd, name, expected, body, *, owner=(0, 0)):
    before = checked_module(parent_fd, name, expected, owner)
    require(before.st_dev == os.fstat(staging_fd).st_dev, 'Module and private staging must share a filesystem')
    temporary = '.connection-health-' + secrets.token_hex(12)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=staging_fd)
    try:
        with os.fdopen(fd, 'wb') as out:
            if (os.fstat(fd).st_uid, os.fstat(fd).st_gid) != owner:
                os.fchown(fd, *owner)
            out.write(body)
            out.flush()
            os.fchmod(fd, 0o644)
            os.fsync(fd)
            new_inode = os.fstat(fd).st_ino
        current = checked_module(parent_fd, name, expected, owner)
        require(os.path.samestat(before, current), 'Health module replaced during preparation')
        # Both directories are pinned. rename replaces the named entry atomically
        # and never opens anything in the user-writable destination for writing.
        os.replace(temporary, name, src_dir_fd=staging_fd, dst_dir_fd=parent_fd)
        os.fsync(parent_fd)
        after = checked_module(parent_fd, name, hashlib.sha256(body).hexdigest(), owner)
        require(after.st_ino == new_inode, 'Installed health module changed during verification')
    finally:
        try:
            os.unlink(temporary, dir_fd=staging_fd)
        except FileNotFoundError:
            pass


def replace_module(expected, body, backup):
    trusted(backup)
    require(backup.parent == BACKUPS and stat.S_IMODE(backup.stat().st_mode) == 0o700,
            'Health module must be staged inside its private backup')
    with directory_fd(MODULE.parent) as parent, directory_fd(backup) as staging:
        install_checked_module(parent, staging, MODULE.name, expected, body)
        with directory_fd(MODULE.parent) as reopened:
            require(os.path.samestat(os.fstat(parent), os.fstat(reopened)), 'Installed module directory moved')


def get_acl(path):
    return call(['/usr/bin/getfacl', '-cEnp', path], owner=True).decode()


def account(user):
    import grp
    import pwd
    import spwd
    try:
        item = pwd.getpwnam(user)
    except KeyError:
        call(['/usr/sbin/useradd', '--system', '--user-group', '--no-create-home',
              '--home-dir', '/nonexistent', '--shell', '/usr/sbin/nologin', user])
        item = pwd.getpwnam(user)
    require(0 < item.pw_uid < 1000 and grp.getgrgid(item.pw_gid).gr_name == user
            and item.pw_dir == '/nonexistent' and item.pw_shell == '/usr/sbin/nologin'
            and set(os.getgrouplist(user, item.pw_gid)) == {item.pw_gid}
            and spwd.getspnam(user).sp_pwdp.startswith(('!', '*')), 'Unexpected service identity')


def preservation():
    day = datetime.now(ZoneInfo('Europe/Athens')).date().isoformat()
    closed = {p.name: digest(p) for p in HISTORY.glob('????-??-??.json') if p.stem < day}
    require(closed, 'Missing closed History baseline')
    return {'reports': digest(FEED), 'closed': closed}


def verify_preserved(baseline):
    require(digest(FEED) == baseline['reports'] and
            all(digest(HISTORY / name) == value for name, value in baseline['closed'].items()),
            'Closed History or published reports differ from baseline')


def healthy(energy, since, now):
    def recent(t):
        return type(t) in (float, int) and max(since, now - 90) <= t <= now + 5
    checks = energy.get('health', {}).get('checks', {})
    return (energy.get('status') in ('live', 'partial') and recent(energy.get('updated_at'))
            and set(checks) == {'vpn', 'dongle', 'collector', 'inverter'}
            and all(c.get('state') == 'up' and recent(c.get('checked_at')) for c in checks.values()))


def live(since=0, minutes=False):
    deadline = time.monotonic() + (175 if minutes else 12)
    while True:
        try:
            energy = json.loads((RUNTIME / 'energy.json').read_bytes())
            now = time.time()
            if healthy(energy, since, now):
                stamp = energy['updated_at']
                day = datetime.fromtimestamp(stamp, ZoneInfo('Europe/Athens')).date().isoformat()
                points = json.loads((HISTORY / (day + '.json')).read_bytes())['points']
                minute = int(stamp // 60) * 60
                if (not minutes or minute > int(since // 60) * 60) and any(
                        p.get('t') == minute and p.get('counts', {}).get('load', 0) > 0 for p in points):
                    return
        except (FileNotFoundError, ValueError, KeyError):
            pass
        require(time.monotonic() < deadline, 'Fresh measurements, four health checks and recording were not verified')
        time.sleep(2)


def write_json(path, obj):
    temp = path.with_suffix('.next')
    temp.write_text(json.dumps(obj, indent=2))
    temp.replace(path)


def base_preflight():
    with directory_fd(MODULE.parent) as parent:
        metadata = checked_module(parent, MODULE.name, ORIGINAL[MODULE])
        require(metadata.st_dev == ROOT.stat().st_dev, 'Hardening folder and module must share a filesystem')
    for path, expected in ORIGINAL.items():
        require(path.resolve(strict=True) == path and digest(path) == expected, f'Installed baseline changed: {path}')
    for path in FILES:
        require(not path.exists() and not path.is_symlink(), f'Unexpected existing destination: {path}')
    require(call(['systemctl', 'is-active', UNIT]).strip() == b'active', 'Exporter inactive')
    require(call(['systemctl', 'show', '-p', 'User', '--value', UNIT]).strip() == b'shini', 'Unexpected current exporter user')
    require(Path('/sys/module/apparmor/parameters/enabled').read_text().strip() == 'Y', 'AppArmor disabled')
    require('homeenergy-exporter (' not in Path('/sys/kernel/security/apparmor/profiles').read_text(), 'Profile name already in use')
    require(not Path('/run/homeenergy-health').exists(), 'Health runtime name already in use')
    require(digest(RELEASE / 'connection_probe.py') == ORIGINAL[WEB / 'server/connection_probe.py'], 'Probe baseline mismatch')
    for p in (*WRITER_PATHS, FEED):
        require(p.resolve(strict=True) == p, 'Unexpected symlink in production data path')
    live()


def save_state(backup, state):
    write_json(backup / 'state.json', state)


def smoke_properties(text):
    properties = ['PrivateTmp=yes', 'PrivateDevices=yes', 'ProtectSystem=strict',
                  'NoNewPrivileges=yes', f'ReadWritePaths={RUNTIME.as_posix()}', 'RestrictAddressFamilies=AF_UNIX']
    for line in text.splitlines():
        line = line.strip()
        if line == f'ExecStartPre=/usr/bin/python3 -I -B {SERVICES.as_posix()}/verify-exporter-access.py --confinement':
            continue  # The full preflight repeats the service's per-start checks.
        if line and not line.startswith(('[', '#', ';')):
            require(not line.startswith(('Exec', 'Type=')), 'Unsupported exporter override in preflight')
            if line not in properties:
                properties.append(line)
    return properties


def smoke():
    properties = smoke_properties((RELEASE / FILES[DROP]).read_text())
    try:
        call(['systemd-run', '--quiet', '--pipe', '--wait', '--collect',
          f'--unit=homeenergy-exporter-preflight-{os.getpid()}',
          *['--property=' + prop for prop in properties],
          '/usr/bin/python3', '-I', '-B', SERVICES / 'verify-exporter-access.py'], timeout=45)
    except RuntimeError as err:
        raise RuntimeError(f'Exporter preflight failed. See journalctl -u homeenergy-exporter-preflight-{os.getpid()}.service') from err


def restore(backup):
    trusted(backup)
    require(backup.parent == BACKUPS and re.fullmatch(r'[0-9TZ-]+-exporter-[a-zA-Z0-9_]+', backup.name),
            'Unexpected exporter backup directory')
    state = json.loads((backup / 'state.json').read_text())
    require(state['release'] == str(RELEASE), 'Use the original verified release for rollback')
    if state['cutover']:
        call(['systemctl', 'stop', UNIT])
    if state['probe_started']:
        call(['systemctl', 'disable', '--now', TIMER])
        call(['systemctl', 'stop', PROBE])
        if Path('/run/homeenergy-health').exists():
            # The checked baseline required the runtime directory to be absent.
            call(['systemctl', 'clean', '--what=runtime', PROBE])
    candidate_hash = digest(RELEASE / 'connection_health.py')
    if state['module'] and digest(MODULE) != ORIGINAL[MODULE]:
        require(digest(MODULE) == candidate_hash and digest(backup / 'connection_health.py') == ORIGINAL[MODULE],
                'Exporter module drift; preserve backup for review')
        replace_module(candidate_hash, (backup / 'connection_health.py').read_bytes(), backup)
    if state['profile'] and 'homeenergy-exporter (' in Path('/sys/kernel/security/apparmor/profiles').read_text():
        call(['/usr/sbin/apparmor_parser', '-R', '-T', PROFILE])
    for path in reversed(list(FILES)):
        if str(path) in state['installed'] and path.exists():
            require(digest(path) == digest(RELEASE / FILES[path]), f'Installed file drift: {path}')
            path.unlink()
    for p in WRITER_PATHS:
        if str(p) in state['acl']:
            call(['setfacl', '--set-file=-', p], data=state['acl'][str(p)].encode(), owner=True)
    # A rollback journal is disposable only to SQLite. Restore its ACL if the
    # original still exists; if the new account owns a replacement, grant the old writer access.
    journal = DB.with_name(DB.name + '-journal')
    if state['cutover'] and journal.exists():
        info = journal.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'Unexpected SQLite journal')
        old = state.get('journal')
        if old and info.st_ino == old['ino'] and journal.owner() == 'shini':
            call(['setfacl', '--set-file=-', journal], owner=True, data=old['acl'].encode())
        elif journal.owner() == EXPORTER:
            call(['runuser', '-u', EXPORTER, '--', '/usr/bin/setfacl', '-m', 'u:shini:rw', journal])
    call(['systemctl', 'daemon-reload'])
    if state['cutover']:
        call(['systemctl', 'start', UNIT])
        live(minutes=True, since=time.time())
    verify_preserved(state['data'])
    print(f'Exporter rollback verified. Backup retained at {backup}.', flush=True)


def apply():
    base_preflight()
    secure_directory(BACKUPS, 0o700)
    secure_directory(SERVICES, 0o755)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = Path(tempfile.mkdtemp(prefix=stamp + '-exporter-', dir=BACKUPS))
    (backup / 'connection_health.py').write_bytes(MODULE.read_bytes())
    state = dict(release=str(RELEASE), data=preservation(), installed=[], acl={},
                 profile=False, probe_started=False, module=False, cutover=False)
    save_state(backup, state)
    print(f'Private exporter rollback backup: {backup}', flush=True)
    try:
        for user in (EXPORTER, HELPER):
            account(user)
        for path, name in FILES.items():
            if path == DROP:
                continue  # Keep the original service definition until the smoke check passes.
            state['installed'].append(str(path))
            save_state(backup, state)
            install_new(path, (RELEASE / name).read_bytes())
        call(['apparmor_parser', '-Q', '-K', PROFILE])
        state['profile'] = True
        save_state(backup, state)
        call(['apparmor_parser', '-a', '-K', PROFILE])
        for p in WRITER_PATHS:
            state['acl'][str(p)] = get_acl(p)
            save_state(backup, state)
            call(['setfacl', '-m', f'u:{EXPORTER}:' + ('rwx' if p.is_dir() else 'rw'), p], owner=True)
        call(['systemctl', 'daemon-reload'])
        state['probe_started'] = True
        save_state(backup, state)
        call(['systemctl', 'enable', '--now', TIMER])
        call(['systemctl', 'start', PROBE])
        smoke()
        state['module'] = True
        save_state(backup, state)
        replace_module(ORIGINAL[MODULE], (RELEASE / 'connection_health.py').read_bytes(), backup)
        state['installed'].append(str(DROP))
        save_state(backup, state)
        install_new(DROP, (RELEASE / FILES[DROP]).read_bytes())
        call(['systemctl', 'daemon-reload'])
        state['cutover'] = True
        save_state(backup, state)
        call(['systemctl', 'stop', UNIT])
        journal = DB.with_name(DB.name + '-journal')
        if journal.exists():
            require(journal.owner() == 'shini' and journal.resolve(strict=True) == journal, 'Unexpected journal owner')
            state['journal'] = dict(ino=journal.stat().st_ino, acl=get_acl(journal))
            save_state(backup, state)
            call(['setfacl', '-m', f'u:{EXPORTER}:rw', journal], owner=True)
        since = time.time()
        call(['systemctl', 'start', UNIT])
        live(since, minutes=True)
        pid = int(call(['systemctl', 'show', UNIT, '-p', 'MainPID', '--value']))
        require(Path(f'/proc/{pid}/attr/current').read_text().strip() == EXPORTER + ' (enforce)', 'Exporter unconfined')
        verify_preserved(state['data'])
        print('Exporter isolated; four fresh checks, new minute, closed History and reports verified.', flush=True)
    except BaseException:
        restore(backup)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--rollback', type=Path)
    args = parser.parse_args()
    require(os.geteuid() == 0 and sys.flags.isolated and sys.dont_write_bytecode,
            'Run the verified release as root with /usr/bin/python3 -I -B')
    trusted(RELEASE)
    require(RELEASE.parent == ROOT / 'releases' and re.fullmatch('[a-f0-9]{64}', RELEASE.name),
            'Expected an independently verified release directory')
    for name in {*FILES.values(), 'connection_health.py', Path(__file__).name}:
        trusted(RELEASE / name)
    # Serialize apply/rollback even when two administrators invoke the release.
    import fcntl
    with (ROOT / 'exporter.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def terminate(_signal, _frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, terminate)
        if args.apply:
            apply()
        else:
            restore(args.rollback)


if __name__ == '__main__':
    main()
