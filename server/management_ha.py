"""Small, fixed EyeBond Local adapter for the Management service."""
from dataclasses import dataclass
from datetime import datetime
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import stat
import time


PREFIX = 'living_room_anenji_anj_11kw_48v_wifi_'
MONITOR = 'anenji_anj_11kw_48v_wifi_p_'
ENERGY = Path('/var/www/homeenergy/runtime/energy.json')
# Each entry pins both the Home Assistant control and EyeBond register.
CONTROLS = {
    'output': ('select', 'output_source_priority', 601),
    'charge': ('select', 'charge_source_priority', 632),
    'grid': ('number', 'low_dc_protection_soc_in_grid_mode', 647),
    'return': ('number', 'return_to_solar_battery_utility_threshold', 648),
    'cutoff': ('number', 'low_dc_cut_off_soc', 650),
    'maxCharge': ('number', 'max_charge_current', 640),
    'maxAC': ('number', 'max_ac_charge_current', 641),
    'auxiliaryOutput': ('select', 'secondary_output_priority', 602),
    'outputStart': ('time', 'secondary_output_priority_start_time', 603),
    'outputEnd': ('time', 'secondary_output_priority_end_time', 604),
    'auxiliaryCharge': ('select', 'secondary_charging_priority', 633),
    'chargeStart': ('time', 'secondary_charging_priority_start_time', 634),
    'chargeEnd': ('time', 'secondary_charging_priority_end_time', 635),
    'buzzer': ('select', 'buzzer_mode', 678),
    'backlight': ('switch', 'lcd_backlight', 679),
    'autoReturn': ('switch', 'lcd_auto_return', 680),
}
PROTECTED = {
    'batteryType': ('select', 'battery_type', 630),
    'inputMode': ('select', 'input_mode', 677),
    'restartOverload': ('switch', 'overload_restart', 682),
    'restartTemperature': ('switch', 'over_temperature_restart', 683),
}
ALL = CONTROLS | PROTECTED
# EyeBond can report 200 A. This inverter is rated for 160 A combined.
WRITE_LIMITS = {
    'grid': (0, 100), 'return': (0, 100), 'cutoff': (5, 30),
    'maxCharge': (10, 160), 'maxAC': (10, 100),
}
CURRENT_LIMITS = ('maxCharge', 'maxAC')
CHARGING_CONTROLS = frozenset({'charge', *CURRENT_LIMITS})
CHARGING_ADVISORY = 'Stop active battery charging before changing this setting.'
RUNNING_CONFIRM = frozenset({'output', 'grid', 'return', 'auxiliaryOutput', 'auxiliaryCharge'})
ALWAYS_CONFIRM = {'cutoff', *CHARGING_CONTROLS, *RUNNING_CONFIRM}
CHOICES = {
    'output': ('PV-Utility-Battery', 'PV-Battery-Utility', 'PV-Utility-Battery (Grid-Tied PV)'),
    'charge': ('PV Priority', 'PV and Utility', 'PV Only', 'PV Priority With Load Reserve'),
    'auxiliaryOutput': ('OFF', 'SUB', 'SBU', 'SUF'),
    'auxiliaryCharge': ('OFF', 'SOF', 'SNU', 'OSO', 'SOR'),
    'buzzer': ('Beeps Only In Fault Mode', 'Beeps Off', 'Beeps On', 'Mute When Input Source Changes'),
    'batteryType': ('AGM', 'Flooded', 'User', 'Li2', 'Li4', 'LiB'),
    'inputMode': ('APL', 'UPS', 'GNT'),
}
SCHEDULES = (('auxiliaryOutput', 'outputStart', 'outputEnd'),
             ('auxiliaryCharge', 'chargeStart', 'chargeEnd'))
GUARDS = ('configuration_safe_mode', 'remote_control_enabled', 'battery_connected',
          'charging_active', 'fault_active', 'battery_protection_active',
          'thermal_warning_active', 'load_protection_active')
CLOCK = 'sensor.' + MONITOR + 'inverter_time'
MODE = 'sensor.' + MONITOR + 'operating_mode'
WRITE_TIMEOUT = 30
READBACK_TIMEOUT = 20
HHMM = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]')


class Unavailable(Exception):
    """Missing, stale, inconsistent, or unconfirmed device state."""


class WriteNotSent(Unavailable):
    """The health or time check failed before dispatch."""


class WriteTimeout(Unavailable):
    """HA may still complete the submitted command."""


def entity(key):
    domain, suffix, _ = ALL[key]
    return domain + '.' + PREFIX + suffix


def valid_value(key, value):
    if key not in CONTROLS:
        return False
    kind = CONTROLS[key][0]
    if kind == 'switch':
        return type(value) is bool
    if kind == 'number':
        low, high = WRITE_LIMITS[key]
        return type(value) is int and low <= value <= high
    if kind == 'time':
        return isinstance(value, str) and HHMM.fullmatch(value) is not None
    return isinstance(value, str) and value in CHOICES[key]


def service_call(key, value):
    if not valid_value(key, value):
        raise ValueError('Unsupported control or value')
    domain = CONTROLS[key][0]
    action, data = {
        'select': ('select_option', {'option': value}),
        'number': ('set_value', {'value': value}),
        'time': ('set_value', {'time': str(value) + ':00'}),
        'switch': ('turn_on' if value else 'turn_off', {}),
    }[domain]
    return f'/api/services/{domain}/{action}', {'entity_id': entity(key), **data}


def plan(current, changes):
    """Validate the whole draft and keep intermediate thresholds/schedules valid."""
    if not isinstance(changes, dict) or not changes or any(
            not valid_value(k, v) or v == current[k] for k, v in changes.items()):
        raise ValueError('Invalid draft')
    target = current | changes
    if not target['cutoff'] < target['grid'] < target['return'] <= 100:
        raise ValueError('Invalid thresholds')
    if target['maxAC'] >= target['maxCharge']:
        raise ValueError('AC charging current must be below total')
    # Lower the smallest limit first, raise the largest first. Each confirmed
    # intermediate state must remain valid even if the next write never occurs.
    order = []
    for limits in (('cutoff', 'grid', 'return'), ('maxAC', 'maxCharge')):
        order.extend(k for k in limits if target[k] < current[k])
        order.extend(k for k in reversed(limits) if target[k] > current[k])
    for mode, start, end in SCHEDULES:
        if target[mode] != 'OFF':
            if target[start] == target[end]:
                raise ValueError('Invalid times')
            if current[mode] != 'OFF' and (start in changes or end in changes):
                raise ValueError('Deactivate schedule before editing times')
        # Disable before changing times, enable only after successful time readback.
        order.extend([mode, start, end] if target[mode] == 'OFF' else [start, end, mode])
    order.extend(['buzzer', 'backlight', 'autoReturn', 'charge', 'output'])
    return [k for k in order if k in changes]


def needs_charging_review(keys, charging):
    return charging and any(key in CHARGING_CONTROLS for key in keys)


def fresh(stamp, now):
    return type(stamp) in (float, int) and -5 <= now - stamp <= 90


def read_health():
    fd = os.open(ENERGY, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Unavailable()
        return json.loads(stream.read(65537))


def check_health(snapshot, now):
    checks = snapshot['health']['checks']
    if (snapshot['status'] != 'live' or not fresh(snapshot['generated_at'], now)
            or not fresh(snapshot['updated_at'], now)
            or any(checks[k]['state'] != 'up' or not fresh(checks[k]['checked_at'], now)
                   for k in ('vpn', 'dongle', 'collector', 'inverter'))):
        raise Unavailable()


def decode(key, state):
    kind = ALL[key][0]
    if not isinstance(state, str):
        raise Unavailable()
    if kind == 'switch' and state in ('on', 'off'):
        return state == 'on'
    if kind == 'time' and HHMM.fullmatch(state.removesuffix(':00') if len(state) == 8 else state):
        return state[:5]
    if kind == 'number':
        value = float(state)
        if key in CURRENT_LIMITS and 0 <= value <= 200:
            return value
        if key not in CURRENT_LIMITS and 0 <= value <= 100 and value.is_integer():
            return int(value)
    if kind == 'select' and state in CHOICES[key]:
        return state
    raise Unavailable()


def supported_controls(key, attrs):
    """Do not offer a fixed control if live capabilities have changed."""
    kind = CONTROLS[key][0]
    if kind == 'select':
        choices = attrs.get('choices')
        if not isinstance(choices, list):
            return False
        expected = set(CHOICES[key])
        labels = {item.get('label') for item in choices if isinstance(item, dict)}
        if not expected.issubset(labels):
            return False
        if 'options' in attrs:
            return isinstance(attrs['options'], list) and expected.issubset(attrs['options'])
    if kind == 'number':
        maximum = 200 if key in CURRENT_LIMITS else 100
        for field, expected in (('minimum', 0), ('maximum', maximum), ('min', 0), ('max', maximum)):
            if field in ('min', 'max') and field not in attrs:
                continue
            if type(attrs.get(field)) not in (int, float) or attrs[field] != expected:
                return False
        step = attrs.get('step')
        # A tenth-amp HA step supports every whole-amp value offered here.
        steps = (0.1, 1) if key in CURRENT_LIMITS else (1,)
        if step is not None and (type(step) not in (int, float) or step not in steps):
            return False
    return True


def policy(key, attrs, guards, mode):
    if any(guards[k] for k in ('fault_active', 'thermal_warning_active',
                               'load_protection_active', 'battery_protection_active')):
        return 'fault'
    if (guards['configuration_safe_mode'] or not guards['remote_control_enabled']
            or not guards['battery_connected'] or attrs.get('editable') is not True
            or attrs.get('policy_editable') is not True or attrs.get('blocked_by_inverter') is not False
            or attrs.get('blocked', {}).get('active') is not False
            or attrs.get('tested') is not True or attrs.get('experimental') is not False
            or attrs.get('reboot_required') is not False or attrs.get('reasons') != []
            or not supported_controls(key, attrs)):
        return 'policy'
    return operating_restriction(key, attrs, guards, mode)


def operating_restriction(key, attrs, guards, mode):
    """Keep unknown operating states and warnings outside the confirmation exception."""
    unsafe = attrs.get('unsafe_while_running')
    warnings = attrs.get('warnings')
    standby = mode.casefold() in ('standby', 'stand-by')
    if key in CHARGING_CONTROLS:
        if unsafe is not False or (not standby and mode not in ('Mains', 'Off-Grid')):
            return 'policy'
        if guards['charging_active'] and warnings == [CHARGING_ADVISORY]:
            return None
    if key in RUNNING_CONFIRM and type(unsafe) is not bool:
        return 'policy'
    if not standby:
        if key in RUNNING_CONFIRM:
            if mode not in ('Mains', 'Off-Grid'):
                return 'policy'
            # Only EyeBond's single mode-specific advisory can be acknowledged.
            if unsafe and warnings == [f"Changing this setting while inverter mode is '{mode}' may be unsafe."]:
                return None
        elif key == 'cutoff' or unsafe is not False:
            return 'running'
    if warnings != []:
        return 'policy'
    return None


@dataclass
class Snapshot:
    values: dict
    blocked: dict
    confirm: list
    charging: bool

    @property
    def revision(self):
        encoded = json.dumps(self.values, sort_keys=True, separators=(',', ':'), allow_nan=False)
        return hashlib.sha256(encoded.encode()).hexdigest()

    def public(self):
        return dict(values=self.values, revision=self.revision,
                    blocked=self.blocked, confirm=self.confirm, charging=self.charging)


def parse_snapshot(fetch, now):
    """Project allowlisted state only. Constant controls do not need to change to be fresh."""
    records = {key: fetch(entity(key)) for key in ALL}
    mode = fetch(MODE)['state']
    if not isinstance(mode, str) or not mode or mode in ('unknown', 'unavailable'):
        raise Unavailable()
    guards = {}
    for key in GUARDS:
        state = fetch('binary_sensor.' + MONITOR + key)['state']
        if state not in ('on', 'off'):
            raise Unavailable()
        guards[key] = state == 'on'
    heartbeat = fetch(CLOCK)
    stamp = datetime.fromisoformat(heartbeat['last_changed'])
    if (not stamp.tzinfo or not fresh(stamp.timestamp(), now)
            or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]', heartbeat['state'])):
        raise Unavailable()
    values, blocked, confirm = {}, {}, []
    for key, record in records.items():
        attrs = record['attributes']
        if record['entity_id'] != entity(key) or attrs.get('register') != ALL[key][2]:
            raise Unavailable()
        values[key] = decode(key, record['state'])
        if key in CONTROLS:
            reason = policy(key, attrs, guards, mode)
            if reason:
                blocked[key] = reason
            if key in ALWAYS_CONFIRM or attrs.get('requires_confirm') is not False:
                confirm.append(key)
    return Snapshot(values, blocked, confirm, guards['charging_active'])


READ_FAILURES = (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError,
                 OverflowError, RecursionError)


class HomeAssistant:
    """Fixed loopback REST client. No proxy, redirects, write retries or state overrides."""

    def __init__(self, token, *, writable=False, health=read_health, connection=HTTPConnection):
        self._token = token
        self.writable = writable
        self.health = health
        self.connection = connection

    def _request(self, method, path, deadline, body=None):
        now = time.monotonic()
        deadline = min(deadline, now + (WRITE_TIMEOUT if method == 'POST' else 3))
        timeout = deadline - now
        if timeout <= 0:
            if method == 'POST':
                raise WriteNotSent()
            raise TimeoutError()
        conn = self.connection('127.0.0.1', 8123, timeout=timeout)
        try:
            headers = {'Authorization': 'Bearer ' + self._token, 'Content-Type': 'application/json'}
            conn.request(method, path, body=json.dumps(body) if body else None, headers=headers)
            response = conn.getresponse()
            if response.status != 200 or response.headers.get_content_type() != 'application/json':
                raise Unavailable()
            raw = response.read(262145)
            if time.monotonic() >= deadline:
                raise TimeoutError()
            if len(raw) > 262144:
                raise Unavailable()
            return json.loads(raw)
        finally:
            conn.close()

    def _state(self, name, deadline):
        record = self._request('GET', '/api/states/' + name, deadline)
        if record['entity_id'] != name or record['attributes'].get('restored'):
            raise Unavailable()
        return record

    def snapshot(self, deadline):
        try:
            check_health(self.health(), time.time())
            result = parse_snapshot(lambda name: self._state(name, deadline), time.time())
            check_health(self.health(), time.time())
            return result
        except READ_FAILURES as exc:
            raise Unavailable() from exc

    def apply_one(self, key, value, deadline):
        if not self.writable:
            raise PermissionError('Read-only')
        path, data = service_call(key, value)
        try:
            check_health(self.health(), time.time())
        except (Unavailable, *READ_FAILURES) as exc:
            raise WriteNotSent() from exc
        try:
            response = self._request('POST', path, deadline, data)
            if not isinstance(response, list):
                raise Unavailable()
            # A completed HA action alone does not establish the resulting state.
            end = min(deadline, time.monotonic() + READBACK_TIMEOUT)
            while time.monotonic() < end:
                check_health(self.health(), time.time())
                record = self._state(entity(key), end)
                if (record['attributes'].get('register') == ALL[key][2]
                        and decode(key, record['state']) == value):
                    return
                time.sleep(max(0, min(.5, end - time.monotonic())))
            raise WriteTimeout()
        except TimeoutError as exc:
            raise WriteTimeout() from exc
        except READ_FAILURES as exc:
            raise Unavailable() from exc
