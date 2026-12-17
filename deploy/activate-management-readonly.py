"""Install Management read-only, then enable editing via a separate, reversible release."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import zlib


PAYLOAD = None  # Populated on the build host. Contains only explicitly listed files.
BASE = Path('/var/lib/homeenergy-hardening')
RELEASES = BASE / 'releases'
BACKUPS = BASE / 'backups'
CODE = Path('/opt/homeenergy-management')
PRIVATE = Path('/etc/homeenergy-management')
SITE = Path('/var/www/homeenergy/public')
NGINX = Path('/etc/nginx/sites-available/homeenergy.conf')
UNIT = Path('/etc/systemd/system/homeenergy-management.service')
SYSTEMCTL = '/usr/bin/systemctl'
PYTHON = '/usr/bin/python3'
SERVICE = UNIT.name
BACKEND = ('management_control.py', 'management_auth.py', 'management_ha.py')
NEW = ('management.html', 'management.js', 'management-i18n.js', 'management.css')
SHARED = ('app.js', 'interface.css', 'history.html', 'index.html')
WEB = NEW + SHARED
EXAMPLES = ('management.nginx.example', SERVICE + '.example')
FILE_LIST = (*WEB, *('server/' + n for n in BACKEND),
             *('deploy/' + n for n in EXAMPLES), 'deploy/activate-interface.py')
BASELINE = {
    'homeenergy.conf': '81091d8aa3f642dd3e002df57e2ac104637131c5927aa5d419fb3a5ed048c38e',
    'app.js': '63fb11610d1ccc4beb86bf039d6decd582aceeb2f71d96a4a5826740947bd21c',
    'interface.css': '5a05d1e54efa46ff83bd48f144720a535de7757b4315d2986ccc8c94773c3cc5',
    'index.html': '4f6039d2da1eebd76f723024f0902af7885571457b1d12b5af0606afc4c47d1e',
    'history.html': '4578b19601c57b22b1728532285e44305673b053cbfa1e0739e710e25f331383',
}

# The deployed read-only release predates the expanded settings form. A fresh
# read-only install from this checkout already has the newer application files.
READ_ONLY = {
    'homeenergy.conf': 'c324aa67b48838698158dfec8bdd8797784b78123ac946684b6ed3a000bcc832',
    SERVICE: 'f86f5d611dce19daf489a61a3c5dbce29db56d09481e1dcf6f6658059f9b6b45',
    'management_ha.py': '6a4aa773d58be92024c038276410608dd6c276e37e68106520480b0a87fc454e',
    'management_auth.py': '74b64e6867fa1aa7356f9d9eceff977c9989bf3e5ba632272ae4c6abbfdbb123',
    'management_control.py': 'acbfa4bfab84945eefaeb216456c3dbc77a9bc497b6d1d885a376e747d0f797f',
    'management.html': '25c9e7505f1ed8915ac29a72ec7b497078f583d128aeee50aa66777441d4fe1a',
    'management.css': 'd84b3e51d204f2d8c5d12c4904d9f9d8358be84769e06ac275a5565bc917ba3e',
    'management.js': '0ee3aa7f63f0ad2c29e9ca07fdaf3fb178373a53b2edb4e7a4efc7e41847a084',
    'management-i18n.js': '2e09e85b9b44e9f9f38232c2fa397c5887fd7406535f23965b9f2b6ba454bc04',
}
EDIT_PATHS = (*(CODE / n for n in BACKEND), *(SITE / n for n in NEW), UNIT, NGINX)


def require(test, message):
    if not test:
        raise RuntimeError(message)


def sha(body):
    return hashlib.sha256(body).hexdigest()


def build():
    source = Path(__file__).resolve()
    root = source.parents[1]
    require(PAYLOAD is None, 'Build only from source')
    files = {}
    for name in FILE_LIST:
        path = root / name
        require(path.resolve() == path and path.is_file(), 'Invalid build input')
        files[path.name] = path.read_bytes().decode('utf-8').replace('\r\n', '\n')
    packed = base64.b64encode(zlib.compress(json.dumps(files, sort_keys=True).encode(), 9))
    template = source.read_bytes().replace(b'\r\n', b'\n')
    body = template.replace(b'PAYLOAD = None  # Populated', b'PAYLOAD = ' + repr(packed).encode() + b'  # Populated', 1)
    compile(body, 'release.py', 'exec')
    return body


def files():
    data = json.loads(zlib.decompress(base64.b64decode(PAYLOAD, validate=True)))
    require(set(data) == {Path(n).name for n in FILE_LIST}, 'Unexpected file set')
    for name in BACKEND:
        compile(data[name], name, 'exec')
    require('management-demo.js' not in data['management.html']
            and 'id="scenario"' not in data['management.html']
            and all('management.html' in data[n] for n in SHARED[2:]), 'Invalid public markup')
    return {k: v.encode() for k, v in data.items()}


def nginx_config(original, template):
    text = original.decode()
    require(sha(original) == BASELINE[NGINX.name], 'Nginx baseline changed')
    marker = '    # BEGIN Home Energy collector control'
    require(text.count(marker) == 1 and 'management_global' not in text, 'Unexpected routes')
    routes = template.decode().replace('(session|login|logout|activity|save)', '(session|login|logout|activity)')
    require('|save' not in routes and '127.0.0.1:8778' in routes, 'Read-only proxy required')
    routes += '\nlocation = /api/management/save { access_log off; return 403; }\n'
    limits = ('limit_req_zone $binary_remote_addr zone=management_per_ip:1m rate=4r/s;\n'
              'limit_req_zone $server_name zone=management_global:1m rate=12r/s;\n\n')
    return (limits + text.replace(marker, textwrap.indent(routes, '    ') + '\n' + marker)).encode()


def unit_file(template):
    # A one-time GET-only check in the actual service sandbox. An unavailable
    # inverter at a later boot must not prevent the login service from starting.
    item = 'ExecStart=/usr/bin/python3 -I -B /opt/homeenergy-management/management_control.py serve'
    text = template.decode()
    require(text.count(item) == 1 and '--enable-writes' not in text, 'Unit is not read-only')
    return text.replace(item, 'ExecStartPre=-/usr/bin/python3 -I -B /opt/homeenergy-management/management_control.py check\n' + item).encode()


def read(path, size=4_000_000):
    require(path.parent.resolve() == path.parent, 'Unexpected path: ' + str(path))
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= size,
                'Unexpected file: ' + str(path))
        data = stream.read(size + 1)
        require(len(data) == info.st_size, 'File changed during read')
        return data


def trusted(path, private=False):
    for directory in (path, *path.parents):
        st = directory.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
                'Untrusted directory: ' + str(directory))
    if private:
        require(stat.S_IMODE(path.stat().st_mode) == 0o700, 'Private directory required')


def exclusive(path, body, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(body)
        stream.flush()
        os.fchmod(fd, mode)
        os.fsync(fd)
    require(read(path) == body, 'Verification failed: ' + path.name)


def promote(body, prefix='management-'):
    require(os.geteuid() == 0, 'Promotion requires sudo')
    trusted(RELEASES, True)
    dest = RELEASES / (prefix + sha(body))
    if not dest.exists():
        dest.mkdir(mode=0o700)
        exclusive(dest / 'activate.py', body)
    trusted(dest, True)
    require(read(dest / 'activate.py') == body, 'Existing release differs')
    print('Verified private release:', dest)


def run(*command, capture=False, timeout=60):
    result = subprocess.run(command, timeout=timeout, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else ''


def audit_module(data):
    scope = {'__name__': 'origin_checks', '__file__': '/verified/activate-interface.py'}
    exec(compile(data['activate-interface.py'], 'activate-interface.py', 'exec'), scope)
    return scope


def baseline(data, audit):
    for path in (NGINX, *(SITE / n for n in SHARED)):
        require(sha(read(path)) == BASELINE[path.name], 'Baseline changed: ' + path.name)
    require(Path('/etc/nginx/sites-enabled/homeenergy.conf').resolve() == NGINX, 'Wrong Nginx target')
    for path in (UNIT, *(SITE / n for n in NEW)):
        require(not os.path.lexists(path), 'Target already exists: ' + str(path))
    require(run(SYSTEMCTL, 'show', '-p', 'LoadState', '--value', SERVICE, capture=True) == 'not-found',
            'Management already registered')
    with socket.socket() as sock:
        require(sock.connect_ex(('127.0.0.1', 8778)) != 0, 'Management port occupied')
    require(run('/usr/bin/timedatectl', 'show', '-p', 'NTPSynchronized', '--value', capture=True)
            == 'yes', 'Server clock not synchronized')
    unit_file(data[EXAMPLES[1]])
    nginx_config(read(NGINX), data[EXAMPLES[0]])
    feed = sha(read(audit['FEED']))
    audit['verify_http'](BASELINE, feed)
    return feed


def replace(path, body, meta):
    require(path in {*EDIT_PATHS, *(SITE / n for n in SHARED)}, 'Unexpected destination')
    require(path.parent.resolve() == path.parent, 'Unexpected parent')
    # Hold the directory descriptor while installing. Never follow a staged link.
    dfd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    tmp = '.management-' + secrets.token_hex(12)
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(body)
            stream.flush()
            os.fchown(fd, meta['uid'], meta['gid'])
            os.fchmod(fd, meta['mode'])
            os.fsync(fd)
        os.replace(tmp, path.name, src_dir_fd=dfd, dst_dir_fd=dfd)
        os.fsync(dfd)
    finally:
        os.close(dfd)
    require(read(path) == body, 'Install verification failed: ' + path.name)


def enroll(data):
    for folder, mode in ((CODE, 0o755), (PRIVATE, 0o700)):
        if not folder.exists():
            folder.mkdir(mode=mode)
            folder.chmod(mode)
        trusted(folder, folder == PRIVATE)
    for name in BACKEND:
        target = CODE / name
        if not target.exists():
            exclusive(target, data[name], 0o644)
        st = target.lstat()
        require(st.st_uid == 0 and not st.st_mode & 0o022 and read(target) == data[name],
                'Unexpected installed code: ' + name)
    for action, name in (('setup', 'owner.json'), ('token', 'ha.token')):
        if not os.path.lexists(PRIVATE / name):
            print('Private setup, do not share this screen or its contents.', flush=True)
            subprocess.run([PYTHON, '-I', '-B', CODE / 'management_auth.py', action, PRIVATE / name],
                           check=True)
    print('\n--- SAFE STATUS OUTPUT BEGINS HERE ---', flush=True)
    run(PYTHON, '-I', '-B', CODE / 'management_control.py', 'check')


def save_backup(feed):
    trusted(BACKUPS, True)
    prefix = time.strftime('%Y%m%dT%H%M%SZ-management-', time.gmtime())
    backup = Path(tempfile.mkdtemp(prefix=prefix, dir=BACKUPS))
    print('Private rollback backup:', backup, flush=True)
    metadata = {}
    for path in (NGINX, *(SITE / n for n in SHARED)):
        data = read(path)
        require(sha(data) == BASELINE[path.name], 'Baseline changed during setup')
        st = path.lstat()
        metadata[path.name] = dict(uid=st.st_uid, gid=st.st_gid, mode=stat.S_IMODE(st.st_mode))
        exclusive(backup / path.name, data)
    exclusive(backup / 'metadata.json', json.dumps(dict(files=metadata, reports=feed)).encode())
    return backup, metadata


def verify_service(editing=False, check_snapshot=True):
    require(run(SYSTEMCTL, 'is-active', SERVICE, capture=True) == 'active', 'Management inactive')
    require(not run(SYSTEMCTL, 'show', '-p', 'DropInPaths', '--value', SERVICE, capture=True),
            'Unexpected Management overrides')
    pid = run(SYSTEMCTL, 'show', '-p', 'MainPID', '--value', SERVICE, capture=True)
    require(pid.isdigit() and int(pid) > 1, 'Invalid service PID')
    actual = Path('/proc', pid, 'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
    expected = [PYTHON, '-I', '-B', str(CODE / 'management_control.py'), 'serve',
                '--host', 'home.shin1gamix.com', '--host', 'home.shin1gamix.gr']
    if editing:
        expected.append('--enable-writes')
    require(actual == [arg.encode() for arg in expected], 'Unexpected Management command')
    if not check_snapshot:
        return
    pre = run(SYSTEMCTL, 'show', '-p', 'ExecStartPre', '--value', SERVICE, capture=True)
    passed = 'management_control.py check' in pre and re.search(r'code=exited\s*;\s*status=0\b', pre)
    if not passed:
        # Some systemd releases reset ExecStartPre status after the unit is
        # reloaded. Accept only the success event for this specific invocation.
        invocation = run(SYSTEMCTL, 'show', '-p', 'InvocationID', '--value', SERVICE, capture=True)
        require(re.fullmatch(r'[a-f0-9]{32}', invocation), 'No service invocation identifier')
        log = run('/usr/bin/journalctl', '-q', '--no-pager', '-o', 'cat',
                  '_SYSTEMD_UNIT=' + SERVICE, '_SYSTEMD_INVOCATION_ID=' + invocation, capture=True)
        require('Read-only check passed. 20 settings,' in log,
                'Service sandbox could not verify live Home Assistant settings')
    print('Service sandbox verified Home Assistant and the expected access mode.', flush=True)


def http_status(host, route, direct=False):
    base = ['/usr/bin/curl', '--disable', '--silent', '--show-error', '--include',
            '--noproxy', '*', '--max-time', '8', '--http1.1',
            '-H', 'X-Management-Request: 1']
    if direct:
        base += ['-H', 'Host: ' + host, '-H', 'X-Real-IP: 127.0.0.1', 'http://127.0.0.1:8778' + route]
    else:
        base += ['--resolve', host + ':443:127.0.0.1', 'https://' + host + route]
    result = subprocess.run(base, capture_output=True, timeout=12, check=True)
    head, sep, body = result.stdout.partition(b'\r\n\r\n')
    require(sep and head.split()[1] == b'200' and b'no-store' in head.lower()
            and json.loads(body) == {'authenticated': False}, 'Session verification failed')


def verify_web(data, audit, feed, editing=False):
    audit['verify_http']({n: sha(data[n]) for n in WEB}, feed)
    for host in audit['HOSTS']:
        for name in NEW:
            status, headers, body = audit['origin'](host, '/' + name)
            audit['check_headers'](headers)
            mime = {'.html': 'text/html', '.css': 'text/css', '.js': 'javascript'}[Path(name).suffix]
            require(status == 200 and body == data[name] and mime in headers.get('content-type', ''),
                    'Management asset mismatch: ' + host + '/' + name)
        http_status(host, '/api/management/session')
        # A GET can never dispatch a save. Only the API returns this JSON 404.
        status, headers, body = audit['origin'](host, '/api/management/save')
        if editing:
            require(status == 404 and 'no-store' in headers.get('cache-control', '')
                    and json.loads(body) == {'error': 'missing'}, 'Save route failed read-only check')
        else:
            require(status == 403, 'Save route must be disabled')
        require(audit['origin'](host, '/management-demo.js')[0] == 404, 'Demo asset reachable')
        print(host + ': Management files, signed-out session and save route verified.', flush=True)


def rollback(backup, data, audit, installed, unit_created):
    trusted(BACKUPS, True)
    require(backup.parent == BACKUPS and re.fullmatch(r'\d{8}T\d{6}Z-management-[a-zA-Z0-9_-]+', backup.name),
            'Invalid backup path')
    trusted(backup, True)
    metadata = json.loads(read(backup / 'metadata.json'))['files']
    expected = {SITE / n: data[n] for n in WEB}
    expected[NGINX] = nginx_config(read(backup / NGINX.name), data[EXAMPLES[0]])
    for path in installed:
        require(path in expected and read(path) == expected[path], 'Review changed file: ' + str(path))
    for path in (NGINX, *(SITE / n for n in SHARED)):
        if path in installed:
            original = read(backup / path.name)
            require(sha(original) == BASELINE[path.name], 'Changed backup: ' + path.name)
            replace(path, original, metadata[path.name])
    if NGINX in installed:
        run('/usr/sbin/nginx', '-t')
        run(SYSTEMCTL, 'reload', 'nginx')
    for n in NEW:
        target = SITE / n
        if target in installed:
            require(read(target) == data[n], 'New asset changed')
            os.rename(target, backup / ('withdrawn-' + n))
    if unit_created:
        require(read(UNIT) == unit_file(data[EXAMPLES[1]]), 'Unit changed')
        run(SYSTEMCTL, 'disable', '--now', SERVICE)
        os.rename(UNIT, backup / ('withdrawn-' + SERVICE))
        run(SYSTEMCTL, 'daemon-reload')
    audit['verify_http'](BASELINE, sha(read(audit['FEED'])))
    print('Original site verified. Private credentials, inactive code, state and backups retained.')


def activate(data, audit):
    require(all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)), 'Use a private interactive SSH session')
    trusted(UNIT.parent)
    trusted(NGINX.parent)
    trusted(Path('/opt'))
    trusted(PRIVATE.parent)
    require(not os.path.lexists('/var/lib/homeenergy-management')
            and not os.path.lexists('/var/lib/private/homeenergy-management'),
            'Existing Management state requires review')
    feed = baseline(data, audit)
    original_services = audit['services']()
    backup, metadata = save_backup(feed)
    enroll(data)
    installed = []
    unit_created = False
    try:
        # Keep every public route untouched until the isolated service is ready.
        exclusive(UNIT, unit_file(data[EXAMPLES[1]]), 0o644)
        unit_created = True
        run(SYSTEMCTL, 'daemon-reload')
        require(not run(SYSTEMCTL, 'show', '-p', 'DropInPaths', '--value', SERVICE, capture=True),
                'Unexpected Management overrides')
        run(SYSTEMCTL, 'start', SERVICE)
        for attempt in range(25):
            try:
                http_status(audit['HOSTS'][0], '/api/management/session', True)
                break
            except subprocess.CalledProcessError:
                if attempt == 24:
                    raise
                time.sleep(.2)
        verify_service()
        plan = [(SITE / name, data[name]) for name in WEB]
        plan.insert(len(NEW), (NGINX, nginx_config(read(NGINX), data[EXAMPLES[0]])))
        for path, body in plan:
            if path.name in NEW:
                require(not os.path.lexists(path), 'New file appeared')
                meta = dict(uid=0, gid=0, mode=0o644)
            else:
                require(sha(read(path)) == BASELINE[path.name], 'Baseline drift: ' + path.name)
                meta = metadata[path.name]
            try:
                replace(path, body, meta)
            finally:
                if path.exists() and read(path) == body:
                    installed.append(path)
            if path == NGINX:
                run('/usr/sbin/nginx', '-t')
                run(SYSTEMCTL, 'reload', 'nginx')
                for attempt in range(25):
                    if audit['origin'](audit['HOSTS'][0], '/management.html')[0] == 200:
                        break
                    time.sleep(.2)
                else:
                    raise RuntimeError('Management route not active')
        verify_web(data, audit, feed)
        run(SYSTEMCTL, 'enable', SERVICE)
        verify_service()
        require(audit['services']() == original_services, 'Existing service state changed')
        run(PYTHON, '-I', '-B', CODE / 'management_control.py', 'check')
    except BaseException:
        print('Activation failed. Restoring only this release.', flush=True)
        rollback(backup, data, audit, installed, unit_created)
        raise
    print('Read-only Management active. Only Nginx reloaded and Management started.')
    print('Private rollback backup:', backup)
    print('No HA action, inverter change, restart of existing services or report/history write.')


def edit_plan(data, originals):
    """Only a known read-only installation can be given write access."""
    app = {p: data[p.name] for p in EDIT_PATHS if p not in (UNIT, NGINX)}
    installed = {p.name: sha(originals[p]) for p in EDIT_PATHS}
    current = READ_ONLY | {p.name: sha(body) for p, body in app.items()}
    require(installed in (READ_ONLY, current), 'Read-only baseline has changed')
    unit = unit_file(data[EXAMPLES[1]])
    require(unit == originals[UNIT], 'Unexpected service configuration')
    command = b'--host home.shin1gamix.gr\n'
    require(unit.count(command) == 1, 'Expected one server command')
    nginx = originals[NGINX]
    deny = b'    location = /api/management/save { access_log off; return 403; }\n'
    proxy = b'/api/management/(session|login|logout|activity)$'
    require(nginx.count(deny) == nginx.count(proxy) == 1, 'Unexpected Management routes')
    return app | {
        UNIT: unit.replace(command, command.rstrip() + b' --enable-writes\n'),
        NGINX: nginx.replace(deny, b'').replace(proxy, proxy[:-2] + b'|save)$'),
    }


def check_edit(data, audit):
    for folder in (UNIT.parent, NGINX.parent, CODE):
        trusted(folder)
    require(Path('/etc/nginx/sites-enabled/homeenergy.conf').resolve() == NGINX, 'Wrong Nginx site')
    require(run(SYSTEMCTL, 'is-enabled', SERVICE, capture=True) == 'enabled', 'Service not enabled')
    require(run(SYSTEMCTL, 'is-active', SERVICE, capture=True) == 'active', 'Management inactive')
    require(not run(SYSTEMCTL, 'show', '-p', 'DropInPaths', '--value', SERVICE, capture=True),
            'Unexpected Management overrides')
    require(run('/usr/bin/timedatectl', 'show', '-p', 'NTPSynchronized', '--value', capture=True)
            == 'yes', 'Server clock not synchronized')
    originals = {p: read(p) for p in EDIT_PATHS}
    for path in originals:
        info = path.lstat()
        require(info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o644,
                'Unexpected ownership or permissions: ' + path.name)
    plan = edit_plan(data, originals)
    feed = sha(read(audit['FEED']))
    verify_web(data | {p.name: originals[p] for p in originals}, audit, feed)
    print('Read-only baseline and editing plan verified. No changes applied.', flush=True)
    return originals, plan, feed


def install_edit_file(path, expected, target):
    require(read(path) == expected, 'Changed before replacement: ' + path.name)
    if expected != target:
        replace(path, target, dict(uid=0, gid=0, mode=0o644))


def reload_management():
    run(SYSTEMCTL, 'daemon-reload')
    run(SYSTEMCTL, 'restart', SERVICE)
    for attempt in range(25):
        try:
            http_status('home.shin1gamix.com', '/api/management/session', True)
            return
        except subprocess.CalledProcessError:
            if attempt == 24:
                raise
            time.sleep(.2)


def restore_readonly(backup, data, audit):
    trusted(BACKUPS, True)
    require(backup.parent == BACKUPS and re.fullmatch(
        r'\d{8}T\d{6}Z-management-edit-[a-zA-Z0-9_-]+', backup.name), 'Wrong backup directory')
    trusted(backup, True)
    originals = {p: read(backup / p.name) for p in EDIT_PATHS}
    target = edit_plan(data, originals)
    # Close the write path before reverting any public assets.
    run(SYSTEMCTL, 'stop', SERVICE)
    for path in reversed(EDIT_PATHS):
        if read(path) != originals[path]:
            install_edit_file(path, target[path], originals[path])
    run('/usr/sbin/nginx', '-t')
    run(SYSTEMCTL, 'reload', 'nginx')
    reload_management()
    verify_service(check_snapshot=False)
    for host in audit['HOSTS']:
        require(audit['origin'](host, '/api/management/save')[0] == 403, 'Save still routed')
    print('Management restored to read-only. Backup retained at', backup)


def enable_edit(data, audit):
    originals, target, feed = check_edit(data, audit)
    verify_service(check_snapshot=False)
    check = [PYTHON, '-I', '-B', CODE / 'management_control.py', 'check']
    run(*check)
    trusted(BACKUPS, True)
    prefix = time.strftime('%Y%m%dT%H%M%SZ-management-edit-', time.gmtime())
    backup = Path(tempfile.mkdtemp(prefix=prefix, dir=BACKUPS))
    print('Private rollback backup:', backup, flush=True)
    for path, body in originals.items():
        exclusive(backup / path.name, body)
    services = audit['services']()
    try:
        # Keep the Nginx deny in force until the replacement passes a live,
        # GET-only HA check under the actual service identity.
        for path in EDIT_PATHS:
            if path != NGINX:
                install_edit_file(path, originals[path], target[path])
        run(*check)
        reload_management()
        verify_service(editing=True)
        install_edit_file(NGINX, originals[NGINX], target[NGINX])
        run('/usr/sbin/nginx', '-t')
        run(SYSTEMCTL, 'reload', 'nginx')
        for attempt in range(25):
            if audit['origin'](audit['HOSTS'][0], '/api/management/save')[0] != 403:
                break
            time.sleep(.2)
        verify_web(data, audit, feed, editing=True)
        require(all(read(p) == target[p] for p in EDIT_PATHS), 'Release bytes changed')
        require(services == audit['services'](), 'Existing service state changed')
        verify_service(editing=True)
        run(*check)
    except BaseException:
        print('Activation failed. Returning Management to read-only.', flush=True)
        restore_readonly(backup, data, audit)
        raise
    print('Management editing enabled. Sign in again. No inverter commands were sent.')
    print('Private rollback backup:', backup)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--build', action='store_true')
    action.add_argument('--check', action='store_true')
    action.add_argument('--promote', action='store_true')
    action.add_argument('--activate-readonly', action='store_true')
    action.add_argument('--rollback', type=Path)
    action.add_argument('--check-edit', action='store_true')
    action.add_argument('--promote-edit', action='store_true')
    action.add_argument('--enable-editing', action='store_true')
    action.add_argument('--restore-readonly', type=Path)
    args = parser.parse_args()
    if args.build:
        sys.stdout.buffer.write(build())
        return
    os.umask(0o077)
    data = files()
    editing = args.promote_edit or args.enable_editing or args.restore_readonly
    prefix = 'management-edit-' if editing else 'management-'
    if args.promote or args.promote_edit:
        promote(verified_bytes, prefix)
        return
    audit = audit_module(data)
    if args.check_edit:
        check_edit(data, audit)
        return
    if args.check:
        baseline(data, audit)
        print('Read-only preflight passed. No changes applied.')
        return
    require(os.geteuid() == 0, 'Use sudo from an interactive SSH terminal')
    source = Path(__file__)
    trusted(source.parent, True)
    require(source.parent.parent == RELEASES and source.name == 'activate.py'
            and source.parent.name == prefix + sha(read(source)), 'Use the verified root release')
    if args.enable_editing:
        enable_edit(data, audit)
    elif args.restore_readonly:
        restore_readonly(args.restore_readonly, data, audit)
    elif args.rollback:
        rollback(args.rollback, data, audit, [NGINX, *(SITE / n for n in WEB)], True)
    else:
        activate(data, audit)


if __name__ == '__main__':
    main()
