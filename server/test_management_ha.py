"""Exercise the Management adapter entirely in memory, without contacting HA."""
from datetime import datetime, timezone
from email.message import Message
import json
import time
import unittest
from unittest.mock import Mock, patch

import management_ha as ha


# Independent samples pin the expected installed HA names, registers and wire types.
PREFIX = 'living_room_anenji_anj_11kw_48v_wifi_'
MONITOR = 'anenji_anj_11kw_48v_wifi_p_'
SAMPLES = {
    'output': ('select', 'output_source_priority', 601, 'PV-Utility-Battery'),
    'charge': ('select', 'charge_source_priority', 632, 'PV Priority'),
    'grid': ('number', 'low_dc_protection_soc_in_grid_mode', 647, '35.0'),
    'return': ('number', 'return_to_solar_battery_utility_threshold', 648, '45'),
    'auxiliaryOutput': ('select', 'secondary_output_priority', 602, 'OFF'),
    'outputStart': ('time', 'secondary_output_priority_start_time', 603, '00:00:00'),
    'outputEnd': ('time', 'secondary_output_priority_end_time', 604, '00:00:00'),
    'auxiliaryCharge': ('select', 'secondary_charging_priority', 633, 'OFF'),
    'chargeStart': ('time', 'secondary_charging_priority_start_time', 634, '00:00:00'),
    'chargeEnd': ('time', 'secondary_charging_priority_end_time', 635, '00:00:00'),
    'buzzer': ('select', 'buzzer_mode', 678, 'Beeps Only In Fault Mode'),
    'backlight': ('switch', 'lcd_backlight', 679, 'on'),
    'autoReturn': ('switch', 'lcd_auto_return', 680, 'on'),
    'batteryType': ('select', 'battery_type', 630, 'Li2'),
    'cutoff': ('number', 'low_dc_cut_off_soc', 650, '10'),
    'maxCharge': ('number', 'max_charge_current', 640, '100.0'),
    'maxAC': ('number', 'max_ac_charge_current', 641, '30.0'),
    'inputMode': ('select', 'input_mode', 677, 'UPS'),
    'restartOverload': ('switch', 'overload_restart', 682, 'on'),
    'restartTemperature': ('switch', 'over_temperature_restart', 683, 'on'),
}
ROUTING = {'grid', 'return', 'auxiliaryOutput', 'auxiliaryCharge', 'output'}
CHARGING = {'charge', 'maxCharge', 'maxAC'}
CHARGE_WARNING = 'Stop active battery charging before changing this setting.'
PROTECTED = {'batteryType', 'inputMode', 'restartOverload', 'restartTemperature'}


def stamp(now):
    return datetime.fromtimestamp(now, timezone.utc).isoformat()


def make_states(now=None):
    """Home Assistant GET payloads for a healthy synthetic inverter in standby."""
    now = time.time() if now is None else now
    states = {}

    def add(name, value, attrs=None, changed=None):
        states[name] = dict(entity_id=name, state=value, attributes=attrs or {},
                            last_changed=stamp(now if changed is None else changed))

    for key, (kind, suffix, register, value) in SAMPLES.items():
        attrs = dict(register=register, editable=True, policy_editable=True, tested=True,
                     blocked_by_inverter=False, blocked={'active': False}, experimental=False,
                     requires_confirm=key not in CHARGING,
                     unsafe_while_running=key == 'cutoff' or key in ROUTING,
                     reboot_required=False, reasons=[], warnings=[])
        if kind == 'select':
            attrs['choices'] = [{'label': label} for label in ha.CHOICES[key]]
        if key in ('grid', 'return', 'cutoff'):
            attrs.update(minimum=0, maximum=100, step=1)
        if key in ('maxCharge', 'maxAC'):
            attrs.update(minimum=0.0, maximum=200.0, step=0.1)
        add(kind + '.' + PREFIX + suffix, value, attrs, now - 86400)
    add('sensor.' + MONITOR + 'operating_mode', 'Standby')
    add('sensor.' + MONITOR + 'inverter_time', '00:00:01')
    for guard in ('configuration_safe_mode', 'remote_control_enabled', 'battery_connected',
                  'charging_active', 'fault_active', 'battery_protection_active',
                  'thermal_warning_active', 'load_protection_active'):
        enabled = guard in ('remote_control_enabled', 'battery_connected')
        add('binary_sensor.' + MONITOR + guard, 'on' if enabled else 'off')
    return states


def make_health(now=None):
    now = time.time() if now is None else now
    checks = {name: {'state': 'up', 'checked_at': now}
              for name in ('vpn', 'dongle', 'collector', 'inverter')}
    return {'status': 'live', 'generated_at': now, 'updated_at': now, 'health': {'checks': checks}}


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.records = make_states(self.now)
        self.initial = self.snapshot()

    def snapshot(self):
        return ha.parse_snapshot(self.records.__getitem__, self.now)

    def test_installed_registers_and_public_values(self):
        self.assertEqual(set(ha.PROTECTED), PROTECTED)
        self.assertEqual(set(ha.CONTROLS), SAMPLES.keys() - PROTECTED)
        for key, (kind, suffix, register, _) in SAMPLES.items():
            self.assertEqual(ha.entity(key), kind + '.' + PREFIX + suffix)
            self.assertEqual(ha.ALL[key][2], register)
        self.assertEqual(self.initial.values, {
            'output': 'PV-Utility-Battery', 'charge': 'PV Priority', 'grid': 35, 'return': 45,
            'auxiliaryOutput': 'OFF', 'auxiliaryCharge': 'OFF', 'backlight': True,
            'autoReturn': True, 'buzzer': 'Beeps Only In Fault Mode', 'outputStart': '00:00',
            'outputEnd': '00:00', 'chargeStart': '00:00', 'chargeEnd': '00:00',
            'batteryType': 'Li2', 'cutoff': 10, 'maxCharge': 100, 'maxAC': 30,
            'inputMode': 'UPS', 'restartOverload': True, 'restartTemperature': True,
        })
        self.assertIs(type(self.initial.values['grid']), int)
        self.assertIs(self.initial.values['autoReturn'], True)
        self.assertEqual(self.initial.blocked, {})
        self.assertEqual(set(self.initial.confirm), ha.CONTROLS.keys())
        self.assertEqual(set(self.initial.public()), {'revision', 'values', 'blocked', 'confirm', 'charging'})
        self.assertIs(self.initial.public()['charging'], False)
        self.assertNotIn(PREFIX, json.dumps(self.initial.public()))

    def test_revision_tracks_settings_including_protected_fields(self):
        self.records[ha.CLOCK]['state'] = '00:01:03'
        self.assertEqual(self.initial.revision, self.snapshot().revision)
        self.records[ha.entity('inputMode')]['state'] = 'APL'
        self.assertNotEqual(self.initial.revision, self.snapshot().revision)

    def test_action_and_payload_permitted_for_every_control(self):
        values = {
            'output': 'PV-Battery-Utility', 'charge': 'PV Only', 'grid': 40, 'return': 50,
            'cutoff': 20, 'maxCharge': 160, 'maxAC': 100,
            'auxiliaryOutput': 'SUB', 'auxiliaryCharge': 'SNU', 'backlight': True,
            'autoReturn': False, 'buzzer': 'Beeps Off', 'outputStart': '00:03',
            'outputEnd': '01:59', 'chargeStart': '23:59', 'chargeEnd': '00:00',
        }
        self.assertEqual(values.keys(), ha.CONTROLS.keys())
        for key, value in values.items():
            with self.subTest(key=key):
                kind, suffix, _, _ = SAMPLES[key]
                action, fields = {
                    'select': ('select_option', {'option': value}),
                    'number': ('set_value', {'value': value}),
                    'time': ('set_value', {'time': f'{value}:00'}),
                    'switch': ('turn_on' if value else 'turn_off', {}),
                }[kind]
                path, payload = ha.service_call(key, value)
                self.assertEqual(path, f'/api/services/{kind}/{action}')
                self.assertEqual(payload, dict(entity_id=kind + '.' + PREFIX + suffix, **fields))

    def test_unsupported_values_and_protected_fields_have_no_route(self):
        cases = {
            'grid': [True, 1.5, '35', 101, -1], 'return': [False, 50.0, None],
            'autoReturn': ['off', 1], 'backlight': [0, None], 'charge': ['OFF', 'pv only'],
            'output': ['PV Priority', {}], 'auxiliaryOutput': ['OSO'], 'auxiliaryCharge': ['SBU'],
            'chargeStart': ['12:00:00', '8:00', '24:00', '23:60', '', 900],
            'buzzer': ['Always On'], 'entity_id': ['sensor.other'], 'scenario': ['online'],
        }
        for key in PROTECTED:
            cases[key] = [self.initial.values[key], True, 30, 'AGM']
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    with self.assertRaises(ValueError):
                        ha.service_call(key, value)
                    with self.assertRaises(ValueError):
                        ha.plan(self.initial.values, {key: value})

    def test_numeric_write_bounds_are_stricter_than_readback(self):
        for key, low, high in [('maxCharge', 10, 160), ('maxAC', 10, 100), ('cutoff', 5, 30)]:
            with self.subTest(key=key):
                for value in (low, high):
                    self.assertEqual(ha.service_call(key, value)[1]['value'], value)
                for value in (low - 1, high + 1, 200, 15.0, 15.5, '15', None, True, []):
                    with self.assertRaises(ValueError):
                        ha.service_call(key, value)
                self.records[ha.entity(key)]['state'] = str(high + 1)
                self.assertEqual(self.snapshot().values[key], high + 1)

    def test_threshold_sequence_remains_valid_in_both_directions(self):
        for grid, upper in [(45, 50), (74, 90), (25, 30), (11, 100)]:
            values = self.initial.values.copy()
            changes = {'return': upper, 'grid': grid}
            keys = ha.plan(values, changes)
            self.assertCountEqual(keys, changes.keys())
            for key in keys:
                values[key] = changes[key]
                self.assertLess(values['cutoff'], values['grid'])
                self.assertLess(values['grid'], values['return'])

    def test_intermediate_states_keep_cutoff_and_currents_ordered(self):
        lower = {'cutoff': 5, 'grid': 8, 'return': 10, 'maxCharge': 11, 'maxAC': 10}
        upper = {'cutoff': 30, 'grid': 35, 'return': 45, 'maxCharge': 160, 'maxAC': 100}
        mixed = {'cutoff': 12, 'grid': 40, 'return': 41, 'maxCharge': 150, 'maxAC': 80}
        for initial, draft in ((lower, upper), (upper, lower), (upper, mixed), (mixed, upper)):
            values = self.initial.values | initial
            keys = ha.plan(values, draft)
            self.assertCountEqual(keys, draft.keys())
            for key in keys:
                values[key] = draft[key]
                self.assertLess(values['cutoff'], values['grid'])
                self.assertLess(values['grid'], values['return'])
                self.assertLess(values['maxAC'], values['maxCharge'])

    def test_incomplete_or_invalid_drafts(self):
        for draft in (None, [], {}, {'grid': 35}, {'grid': 10}, {'return': 35}, {'grid': 46},
                      {'grid': 60, 'return': 60}, {'auxiliaryOutput': 'SUB'},
                      {'cutoff': 20, 'grid': 20}, {'cutoff': 30, 'grid': 29},
                      {'maxCharge': 29}, {'maxCharge': 60, 'maxAC': 61},
                      {'maxAC': 100}, {'maxCharge': 30}, {'maxCharge': 60, 'maxAC': 60},
                      {'auxiliaryCharge': 'SOF', 'chargeStart': '10:25', 'chargeEnd': '10:25'}):
            with self.subTest(draft=draft), self.assertRaises(ValueError):
                ha.plan(self.initial.values, draft)

    def test_schedule_changes_require_disabled_interval(self):
        for mode, start, end, choice in (('auxiliaryOutput', 'outputStart', 'outputEnd', 'SBU'),
                                         ('auxiliaryCharge', 'chargeStart', 'chargeEnd', 'OSO')):
            activate = {mode: choice, end: '06:00', start: '22:30'}
            self.assertEqual(ha.plan(self.initial.values, activate), [start, end, mode])
            active = self.initial.values | activate
            with self.assertRaises(ValueError):
                ha.plan(active, {start: '21:00'})
            self.assertEqual(ha.plan(active, {end: '06:30', mode: 'OFF'}), [mode, end])

    def test_only_five_running_advisories_can_be_confirmed(self):
        self.assertEqual(ha.RUNNING_CONFIRM, ROUTING)
        for mode in ('Mains', 'Off-Grid'):
            warning = f"Changing this setting while inverter mode is '{mode}' may be unsafe."
            self.records[ha.MODE]['state'] = mode
            for warnings in ([], [warning]):
                with self.subTest(mode=mode, warnings=warnings):
                    for key in ROUTING | {'cutoff'}:
                        self.records[ha.entity(key)]['attributes'].update(
                            requires_confirm=False, warnings=warnings)
                    active = self.records['binary_sensor.' + MONITOR + 'charging_active']
                    active['state'] = 'on'
                    snapshot = self.snapshot()
                    self.assertTrue(ROUTING.issubset(snapshot.confirm))
                    self.assertEqual(snapshot.blocked, {'cutoff': 'running'})
                    active['state'] = 'off'
                    self.assertEqual(self.snapshot().blocked, {'cutoff': 'running'})

    def test_charging_advisory_requires_known_mode_and_matching_conditions(self):
        self.assertEqual(ha.CHARGING_CONTROLS, CHARGING)
        active = self.records['binary_sensor.' + MONITOR + 'charging_active']
        active['state'] = 'on'
        for key in CHARGING:
            self.records[ha.entity(key)]['attributes']['warnings'] = [CHARGE_WARNING]
        for mode in ('Mains', 'Off-Grid', 'Standby', 'Stand-by'):
            self.records[ha.MODE]['state'] = mode
            snapshot = self.snapshot()
            self.assertIs(snapshot.public()['charging'], True)
            self.assertTrue(CHARGING.isdisjoint(snapshot.blocked))
            self.assertTrue(CHARGING.issubset(snapshot.confirm))
        for mode in ('Fault', 'New mode'):
            self.records[ha.MODE]['state'] = mode
            self.assertTrue(CHARGING.issubset(self.snapshot().blocked))
        self.records[ha.MODE]['state'] = 'Mains'
        active['state'] = 'off'
        self.assertTrue(CHARGING.issubset(self.snapshot().blocked))
        active['state'] = 'unavailable'
        with self.assertRaises(ha.Unavailable):
            self.snapshot()

    def test_charging_review_cannot_acknowledge_other_warnings_or_device_blocks(self):
        self.records['binary_sensor.' + MONITOR + 'charging_active']['state'] = 'on'
        self.records[ha.MODE]['state'] = 'Mains'
        for key in CHARGING:
            attrs = self.records[ha.entity(key)]['attributes']
            for warnings in (None, {}, CHARGE_WARNING, [CHARGE_WARNING + ' '],
                             [CHARGE_WARNING, 'Another warning'], [CHARGE_WARNING] * 2):
                attrs['warnings'] = warnings
                self.assertEqual(self.snapshot().blocked[key], 'policy')
            attrs['warnings'] = [CHARGE_WARNING]
            for field, value in (('unsafe_while_running', True), ('unsafe_while_running', None),
                                 ('blocked_by_inverter', True), ('reasons', ['Stop']), ('editable', False)):
                original = attrs[field]
                attrs[field] = value
                self.assertEqual(self.snapshot().blocked[key], 'policy')
                attrs[field] = original
        self.records[ha.entity('backlight')]['attributes']['warnings'] = [CHARGE_WARNING]
        self.assertEqual(self.snapshot().blocked, {'cutoff': 'running', 'backlight': 'policy'})

    def test_running_exception_requires_exact_mode_warning_and_valid_metadata(self):
        self.records[ha.MODE]['state'] = 'Mains'
        note = "Changing this setting while inverter mode is 'Mains' may be unsafe."
        attrs = self.records[ha.entity('grid')]['attributes']
        for warnings in (None, {}, note, [note + ' '], [note, note], [note, 'unsafe'],
                         [note.replace('Mains', 'Off-Grid')], ['Stop active battery charging before changing this setting.']):
            with self.subTest(warnings=warnings):
                attrs['warnings'] = warnings
                self.assertEqual(self.snapshot().blocked['grid'], 'policy')
        del attrs['warnings']
        self.assertEqual(self.snapshot().blocked['grid'], 'policy')
        attrs['warnings'] = []
        for unsafe in (None, 0, 1, 'true'):
            attrs['unsafe_while_running'] = unsafe
            self.assertEqual(self.snapshot().blocked['grid'], 'policy')
        del attrs['unsafe_while_running']
        self.assertEqual(self.snapshot().blocked['grid'], 'policy')
        attrs.update(unsafe_while_running=False, warnings=[note])
        self.assertEqual(self.snapshot().blocked['grid'], 'policy')
        self.records[ha.entity('buzzer')]['attributes']['warnings'] = [note]
        self.assertEqual(self.snapshot().blocked['buzzer'], 'policy')
        for mode in ('Standby', 'Fault', 'New mode'):
            self.records[ha.MODE]['state'] = mode
            attrs.update(unsafe_while_running=True, warnings=[note.replace('Mains', mode)])
            self.assertEqual(self.snapshot().blocked['grid'], 'policy')
            if mode != 'Standby':
                attrs.update(unsafe_while_running=False, warnings=[])
                self.assertEqual(self.snapshot().blocked['grid'], 'policy')

    def test_cutoff_protection_and_confirm_do_not_depend_on_relaxed_metadata(self):
        self.records[ha.entity('cutoff')]['attributes'].update(unsafe_while_running=False,
                                                              requires_confirm=False)
        self.records[ha.MODE]['state'] = 'Mains'
        self.assertEqual(self.snapshot().blocked['cutoff'], 'running')
        self.assertTrue({'maxAC', 'maxCharge', 'cutoff'}.issubset(self.snapshot().confirm))

    def test_each_guard_can_stop_writes(self):
        for name in ha.GUARDS:
            if name == 'charging_active':
                continue
            with self.subTest(name=name):
                self.records = make_states(self.now)
                record = self.records['binary_sensor.' + MONITOR + name]
                record['state'] = 'off' if record['state'] == 'on' else 'on'
                reason = 'fault' if name.endswith('_active') else 'policy'
                self.assertEqual(self.snapshot().blocked, dict.fromkeys(ha.CONTROLS, reason))
                record['state'] = 'unavailable'
                with self.assertRaises(ha.Unavailable):
                    self.snapshot()

    def test_unknown_or_unsafe_metadata_cannot_open_writes(self):
        for prop, value in {
            'policy_editable': False, 'editable': False, 'blocked_by_inverter': True,
            'tested': False, 'experimental': True, 'reboot_required': True, 'reasons': ['idle'],
            'warnings': ['unsupported'], 'blocked': {'active': True},
        }.items():
            with self.subTest(prop=prop):
                self.records = make_states(self.now)
                attrs = self.records[ha.entity('buzzer')]['attributes']
                attrs[prop] = value
                self.assertEqual(self.snapshot().blocked, {'buzzer': 'policy'})
                del attrs[prop]
                self.assertEqual(self.snapshot().blocked, {'buzzer': 'policy'})

    def test_live_capabilities_must_support_the_form(self):
        self.records[ha.entity('output')]['attributes']['choices'].pop()
        self.records[ha.entity('charge')]['attributes']['options'] = ['PV Priority']
        self.records[ha.entity('grid')]['attributes']['maximum'] = 40
        self.records[ha.entity('return')]['attributes']['step'] = 5
        self.assertEqual(self.snapshot().blocked, dict.fromkeys(('output', 'charge', 'grid', 'return'), 'policy'))

    def test_heartbeat_must_be_live_even_if_controls_are_constant(self):
        beat = self.records[ha.CLOCK]
        self.assertEqual(self.snapshot().values, self.initial.values)
        for changed in [stamp(self.now - 91), stamp(self.now + 6), '2026-01-01T10:00:00']:
            beat['last_changed'] = changed
            with self.assertRaises(ha.Unavailable):
                self.snapshot()
        beat['last_changed'] = stamp(self.now)
        for state in ['24:00:00', 'unknown', '12:00']:
            beat['state'] = state
            with self.assertRaises(ha.Unavailable):
                self.snapshot()

    def test_current_capabilities_checked_against_native_range_and_step(self):
        for key in ('maxCharge', 'maxAC'):
            attrs = self.records[ha.entity(key)]['attributes']
            for prop, value in (('minimum', 1), ('maximum', 100), ('min', False), ('max', 150),
                                ('step', 5), ('step', 0.3), ('step', True)):
                with self.subTest(key=key, field=prop, value=value):
                    original = attrs.copy()
                    attrs[prop] = value
                    self.assertEqual(self.snapshot().blocked[key], 'policy')
                    attrs.clear()
                    attrs.update(original)
            for step in (None, 0.1, 1):
                attrs.update(step=step, min=0, max=200)
                self.assertNotIn(key, self.snapshot().blocked)
            del attrs['step']
            self.assertNotIn(key, self.snapshot().blocked)


def response(payload, status=200, media='application/json'):
    headers = Message()
    headers['Content-Type'] = media
    result = Mock(status=status, headers=headers)
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    result.read.side_effect = lambda limit: raw[:limit]
    return result


class TransportTests(unittest.TestCase):
    def setUp(self):
        # A fake clock also bounds delayed-readback tests without sleeping.
        self.now = 1_800_000_000
        clock = patch.object(ha, 'time')
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.clock.time.return_value = self.now
        self.clock.monotonic.return_value = 0
        self.clock.sleep.side_effect = self.advance
        self.states = make_states(self.now)
        self.health = make_health(self.now)
        self.calls = []
        self.transport = Mock(side_effect=self.connect)
        self.adapter = ha.HomeAssistant('sample', writable=True, connection=self.transport,
                                        health=lambda: self.health)

    def advance(self, seconds):
        self.clock.monotonic.return_value += seconds

    def connect(self, host, port, *, timeout):
        self.assertEqual((host, port), ('127.0.0.1', 8123))
        self.assertGreater(timeout, 0)
        conn = Mock()

        def request(method, path, *, body, headers):
            self.assertEqual(headers['Authorization'], 'Bearer sample')
            self.assertEqual(headers['Content-Type'], 'application/json')
            self.calls.append((method, path, body))
            if method == 'GET':
                self.assertIsNone(body)
                self.assertTrue(path.startswith('/api/states/'))
                name = path.removeprefix('/api/states/')
                conn.getresponse.return_value = response(self.states[name])
            else:
                self.assertEqual(method, 'POST')
                conn.getresponse.return_value = response([])

        conn.request.side_effect = request
        return conn

    def test_snapshot_only_reads_fixed_entities(self):
        self.assertEqual(self.adapter.snapshot(8).values['grid'], 35)
        self.assertCountEqual(self.calls, [('GET', '/api/states/' + k, None) for k in self.states])

    def test_incomplete_or_corrupt_states_fail_closed(self):
        for key, invalid in [('grid', 'unknown'), ('grid', '35.5'), ('output', 'unsupported'),
                             ('chargeStart', '12:00:15'), ('maxCharge', 'NaN'), ('maxAC', '201'),
                             ('restartOverload', 'unavailable'), ('inputMode', '')]:
            with self.subTest(key=key):
                self.states = make_states(self.now)
                self.states[ha.entity(key)]['state'] = invalid
                with self.assertRaises(ha.Unavailable):
                    self.adapter.snapshot(8)
        for invalid in ({'entity_id': 'number.some_other_entity'}, {'attributes': {'register': 648}},
                        {'attributes': {'register': 647, 'restored': True}}, {'attributes': None}):
            self.states = make_states(self.now)
            self.states[ha.entity('grid')].update(invalid)
            with self.assertRaises(ha.Unavailable):
                self.adapter.snapshot(8)

    def test_down_missing_or_stale_health_prevents_any_request(self):
        for name in ('vpn', 'dongle', 'collector', 'inverter'):
            for bad in ({'state': 'down'}, {'checked_at': self.now - 91},
                        {'state': 'unknown'}, {'checked_at': self.now + 6}):
                with self.subTest(name=name, bad=bad):
                    self.health = make_health(self.now)
                    self.health['health']['checks'][name].update(bad)
                    with self.assertRaises(ha.Unavailable):
                        self.adapter.snapshot(8)
                    with self.assertRaises(ha.WriteNotSent):
                        self.adapter.apply_one('grid', 40, 8)
        for bad in ({'status': 'partial'}, {'status': 'stale'}, {'updated_at': self.now - 91},
                    {'generated_at': self.now - 91}, {'health': {}}, {'updated_at': None}):
            self.health = make_health(self.now) | bad
            with self.assertRaises(ha.Unavailable):
                self.adapter.apply_one('grid', 40, 8)
        self.transport.assert_not_called()

    def test_health_loss_during_read_rejects_snapshot(self):
        self.adapter.health = Mock(side_effect=[self.health, self.health | {'status': 'offline'}])
        with self.assertRaises(ha.Unavailable):
            self.adapter.snapshot(8)
        self.assertGreater(len(self.calls), 0)

    def test_default_read_only_and_deadline(self):
        readonly = ha.HomeAssistant('sample', connection=self.transport, health=lambda: self.health)
        with self.assertRaises(PermissionError):
            readonly.apply_one('grid', 40, 8)
        with self.assertRaises(ha.Unavailable):
            self.adapter.apply_one('grid', 40, 0)
        self.transport.assert_not_called()

    def test_service_success_requires_matching_state_on_correct_register(self):
        def report_value(seconds):
            self.advance(seconds)
            self.states[ha.entity('grid')]['state'] = '40.0'

        self.clock.sleep.side_effect = report_value
        self.adapter.apply_one('grid', 40, 10)
        method, path, body = self.calls[0]
        self.assertEqual((method, path), ('POST', '/api/services/number/set_value'))
        self.assertEqual(json.loads(body), {'entity_id': ha.entity('grid'), 'value': 40})
        self.assertEqual(self.calls[1:], [('GET', '/api/states/' + ha.entity('grid'), None)] * 2)
        self.states[ha.entity('grid')]['attributes']['register'] = 648
        with self.assertRaises(ha.Unavailable):
            self.adapter.apply_one('grid', 40, 2)

    def test_slow_state_publication_after_success_only_polls_for_confirmation(self):
        def delayed_publication(seconds):
            self.advance(seconds)
            if self.clock.monotonic() >= 15.42:
                self.states[ha.entity('maxAC')]['state'] = '50.0'

        self.clock.sleep.side_effect = delayed_publication
        self.adapter.apply_one('maxAC', 50, 96)
        self.assertGreaterEqual(self.clock.monotonic(), 15.42)
        self.assertLessEqual(self.clock.monotonic(), 20)
        self.assertEqual(self.transport.call_args_list[0].kwargs['timeout'], 30)
        self.assertEqual(self.calls[0][0], 'POST')
        self.assertGreater(len(self.calls), 2)
        for request in self.transport.call_args_list[1:]:
            self.assertLessEqual(request.kwargs['timeout'], 3)
        for call in self.calls[1:]:
            self.assertEqual(call, ('GET', '/api/states/' + ha.entity('maxAC'), None))

    def test_unconfirmed_write_never_reposts(self):
        with self.assertRaises(ha.WriteTimeout):
            self.adapter.apply_one('grid', 40, 3)
        self.assertEqual(self.transport.call_args_list[0].kwargs['timeout'], 3)
        self.assertEqual(sum(method == 'POST' for method, _, _ in self.calls), 1)
        self.assertGreater(len(self.calls), 1)

    def test_failed_or_untrusted_responses_are_not_retried(self):
        for bad in (response([], 302), response([], 401), response([], 503),
                    response([], media='text/html'), response(b'not-json'), response({}),
                    response(b' ' * 262145 + b'[]'), TimeoutError()):
            with self.subTest(bad=bad):
                conn = Mock()
                conn.getresponse.side_effect = [bad]
                self.transport.side_effect = [conn]
                with self.assertRaises(ha.Unavailable):
                    self.adapter.apply_one('backlight', False, 8)
                conn.request.assert_called_once()
                conn.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
