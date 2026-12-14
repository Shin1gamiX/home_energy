"""Read a narrow Home Assistant observation, or deliver confirmed events to Shini Jr."""
import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid
from zoneinfo import ZoneInfo

from grid_alerts import Detector, MONITORING_MESSAGES, PHONE_MESSAGES, Sample, fresh, number


DATABASE = Path('/ha/home-assistant_v2.db')
PROBE = Path('/health/health.json')
OBSERVATION = Path('/observations/latest.json')
STATE = Path('/state/alerts.json')
ENTITY = 'sensor.home_energy_grid_observations'
OVERVIEW = 'https://home.shin1gamix.com/'
CHECK_NAMES = ('vpn', 'dongle', 'collector')
TICK = 3
RETRY_DELAYS = (30, 60, 120, 240)


def save(path, data):
    """Each file has a single writer. Readers only see complete JSON documents."""
    tmp = path.with_suffix('.tmp')
    with tmp.open('w', encoding='utf-8') as stream:
        json.dump(data, stream, allow_nan=False, separators=(',', ':'))
        if path == STATE:
            stream.flush()
            os.fsync(stream.fileno())
    os.replace(tmp, path)


def load(path):
    with path.open('rb') as stream:
        data = stream.read(4097)
    if len(data) > 4096:
        raise ValueError('Oversized alert input')
    return json.loads(data)


def read_sample(db, now):
    row = db.execute(
        'SELECT s.state, s.last_updated_ts, a.shared_attrs FROM states s '
        'JOIN state_attributes a ON s.attributes_id=a.attributes_id '
        'WHERE s.metadata_id=(SELECT metadata_id FROM states_meta WHERE entity_id=?) '
        'ORDER BY s.last_updated_ts DESC LIMIT 1', (ENTITY,)
    ).fetchone()
    if not row or row[0] != '1' or not fresh(row[1], now, 30):
        return None
    attrs = json.loads(row[2])
    if not isinstance(attrs, dict) or attrs.get('restored'):
        return None
    readings = attrs.get('reports')
    if not isinstance(readings, dict):
        return None
    values, stamps = [], []
    for key in ('grid_voltage', 'grid_frequency', 'inverter_time'):
        item = readings.get(key)
        if (not isinstance(item, list) or len(item) != 2 or not isinstance(item[0], str)
                or not number(item[1]) or item[1] > row[1] + 0.001):
            return None
        values.append(item[0])
        stamps.append(item[1])
    # A template tick can straddle two updates. Wait for a complete cohort.
    if max(stamps) - min(stamps) > 1:
        return None
    try:
        clock = datetime.strptime(values[2], '%H:%M:%S')
        seconds = clock.hour * 3600 + clock.minute * 60 + clock.second
        sample = Sample(min(stamps), seconds, float(values[0]), float(values[1]))
    except ValueError:
        return None
    return sample if sample.valid(now) else None


def observe(now):
    with closing(sqlite3.connect(DATABASE.as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
        db.execute('PRAGMA query_only=ON')
        sample = read_sample(db, now)
    raw = load(PROBE)
    if (not isinstance(raw, dict) or not number(raw.get('checked_at'))
            or not isinstance(raw.get('checks'), dict)):
        raise ValueError('Invalid health result')
    checks = {name: raw['checks'].get(name) for name in CHECK_NAMES}
    if any(value not in ('up', 'down', 'unknown') for value in checks.values()):
        raise ValueError('Missing health result')
    return {'at': now, 'sample': asdict(sample) if sample else None,
            'health': {'checked_at': raw['checked_at'], 'checks': checks}}


def inputs(now):
    try:
        data = load(OBSERVATION)
        if isinstance(data, dict) and fresh(data.get('at'), now, 12):
            raw = data.get('sample')
            # A missing poll is when the independent checks are most useful.
            return (Sample(**raw) if raw else None), data.get('health')
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None, None


def alert_payload(pending):
    importance, title, body = PHONE_MESSAGES[pending['event']]
    if pending['event'] == 'monitoring_lost':
        message = MONITORING_MESSAGES.get(pending.get('reason'))
        if message:
            title, detail = message
            body = f'{detail} {body}'
    stamp = datetime.fromtimestamp(pending['at'], ZoneInfo('Europe/Athens'))
    return dict(title=title, body=f'{body} {stamp:%d/%m %H:%M} Athens.',
                link=OVERVIEW, alert_id=pending['id'], importance=importance)


class Notifications:
    """Keep the last confirmed state and any unsent transition across restarts."""
    def __init__(self, state, persist, deliver):
        self.detector = Detector(state.get('confirmed'), state.get('monitoring_alerted', False))
        self.pending = state.get('pending')
        self.persist = persist
        self.deliver = deliver

    def state(self):
        return dict(confirmed=self.detector.confirmed,
                    monitoring_alerted=self.detector.monitoring_alerted,
                    pending=self.pending)

    def tick(self, now, sample, health):
        previous = self.state()
        event = self.detector.update(now, sample, health)
        if event:
            self.pending = dict(event=event, at=now, id=str(uuid.uuid4()), tries=0, next_try=now)
            if event == 'monitoring_lost':
                self.pending['reason'] = self.detector.monitoring_reason
            print('Confirmed', event, 'at', int(now), 'reason', self.pending.get('reason'),
                  'sample', sample, 'health', health, flush=True)
        elif self.pending and not self.still_relevant(now):
            self.pending = None
        if self.state() != previous:
            self.persist(self.state())
        if not self.pending or now < self.pending['next_try'] or not self.ready_to_send():
            return
        try:
            self.deliver(**alert_payload(self.pending))
        except Exception as error:
            # Never log credentials, request details or provider error bodies.
            tries = self.pending['tries']
            print('Delivery failed', type(error).__name__, self.pending['id'], tries + 1, flush=True)
            if tries < len(RETRY_DELAYS):
                self.pending.update(tries=tries + 1, next_try=now + RETRY_DELAYS[tries])
            else:
                self.pending = None
        else:
            print('FCM accepted', self.pending['event'], self.pending['id'], flush=True)
            self.pending = None
        self.persist(self.state())

    def still_relevant(self, now):
        if now - self.pending['at'] > 600:
            return False
        if self.pending['event'] == 'monitoring_lost':
            return self.detector.monitoring_alerted
        return self.detector.confirmed == self.expected_state()

    def expected_state(self):
        return 'present' if self.pending['event'] == 'grid_restored' else 'absent'

    def ready_to_send(self):
        if self.pending['event'] == 'monitoring_lost':
            return not self.detector.reliable
        return self.detector.reliable and self.detector.candidate == self.expected_state()


def run_reader():
    failed = False
    while True:
        now = time.time()
        try:
            data = observe(now)
        except (OSError, ValueError, TypeError, sqlite3.Error) as error:
            if not failed:
                print('Observation unavailable', type(error).__name__, flush=True)
            failed = True
            data = {'at': now, 'sample': None, 'health': None}
        else:
            if failed:
                print('Observation reader recovered', flush=True)
            failed = False
        save(OBSERVATION, data)
        time.sleep(TICK)


def run_notifier():
    import fcntl
    from connector import deliver

    with STATE.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = load(STATE) if STATE.exists() else {}
        notifier = Notifications(state, lambda data: save(STATE, data), deliver)
        print('Grid loss, restoration and monitoring alerts enabled', flush=True)
        while True:
            now = time.time()
            notifier.tick(now, *inputs(now))
            time.sleep(TICK)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=('reader', 'notifier'))
    os.umask(0o077)
    if parser.parse_args().role == 'reader':
        run_reader()
    else:
        run_notifier()
