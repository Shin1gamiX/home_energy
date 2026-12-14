import copy
import json
import sqlite3
import unittest
from unittest.mock import Mock, patch

from grid_alerts import Sample
from grid_alert_worker import ENTITY, Notifications, alert_payload, inputs, read_sample


START = 1_800_000_000


def healthy(at):
    return {'checked_at': at, 'checks': dict.fromkeys(('vpn', 'dongle', 'collector'), 'up')}


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE states_meta (metadata_id INTEGER, entity_id TEXT);
            CREATE TABLE states (metadata_id INTEGER, attributes_id INTEGER, last_updated_ts REAL, state TEXT);
            CREATE TABLE state_attributes (attributes_id INTEGER, shared_attrs TEXT);
        ''')
        self.db.execute('INSERT INTO states_meta VALUES (1,?)', (ENTITY,))
        self.db.execute('INSERT INTO states VALUES (1,1,?,"1")', (START,))
        self.reports = dict(grid_voltage=['0.0', START - 1], grid_frequency=['0', START - 1.01],
                            inverter_time=['23:59:58', START - 1.02])

    def read(self, restored=False):
        self.db.execute('DELETE FROM state_attributes')
        attrs = json.dumps(dict(reports=self.reports, restored=restored))
        self.db.execute('INSERT INTO state_attributes VALUES (1,?)', (attrs,))
        return read_sample(self.db, START)

    def test_numeric_zeroes_on_one_poll_are_preserved(self):
        self.assertEqual(self.read(), Sample(START - 1.02, 86398, 0, 0))

    def test_mixed_samples_restored_and_stale_sources_are_rejected(self):
        self.assertIsNone(self.read(restored=True))
        for value in (['0', START - 11], ['50', START + 1], ['unavailable', START], [False, START]):
            self.reports['grid_frequency'] = value
            self.assertIsNone(self.read())
        del self.reports['grid_frequency']
        self.assertIsNone(self.read())

    def test_stalled_reader_fails_closed(self):
        data = dict(at=START, sample=vars(Sample(START, 123, 0, 0)), health=healthy(START))
        with patch('grid_alert_worker.load', return_value=data):
            self.assertEqual(inputs(START)[0], Sample(START, 123, 0, 0))
            self.assertEqual(inputs(START + 13), (None, None))

    def test_missing_sample_keeps_independent_checks_only_when_reader_is_fresh(self):
        probe = healthy(START)
        probe['checks']['vpn'] = 'down'
        data = dict(at=START, sample=None, health=probe)
        with patch('grid_alert_worker.load', return_value=data):
            self.assertEqual(inputs(START), (None, probe))
            self.assertEqual(inputs(START + 13), (None, None))


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.saved = {}
        self.send = Mock()
        self.restart()

    def restart(self):
        self.worker = Notifications(self.saved, self.persist, self.send)

    def persist(self, data):
        self.saved = copy.deepcopy(data)

    def sample(self, offset, voltage, frequency, **checks):
        t = START + offset
        probe = healthy(t)
        probe['checks'].update(checks)
        self.worker.tick(t, Sample(t, offset, voltage, frequency), probe)

    def test_retries_use_durable_id_and_do_not_repeat_after_restart(self):
        self.send.side_effect = TimeoutError
        for t in range(0, 81, 10):
            self.sample(t, 230, 50)
        for t in range(90, 121, 10):
            self.sample(t, 0, 0)
        self.assertEqual(self.send.call_count, 1)
        first = self.send.call_args.kwargs
        self.assertEqual(first['importance'], 'high')
        self.assertEqual(self.saved['pending']['id'], first['alert_id'])
        self.restart()
        self.send.side_effect = None
        for t in range(130, 211, 10):
            self.sample(t, 0, 0)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.send.call_args.kwargs, first)
        self.assertIsNone(self.saved['pending'])
        self.restart()
        for t in range(220, 301, 10):
            self.sample(t, 231, 50)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.send.call_args.kwargs['importance'], 'info')
        self.assertNotEqual(first['alert_id'], self.send.call_args.kwargs['alert_id'])

    def test_outage_and_return_during_vpn_or_dongle_failure(self):
        for failed in ('vpn', 'dongle'):
            with self.subTest(failed=failed):
                self.send.reset_mock()
                self.saved = {'confirmed': 'present'}
                self.restart()
                for t in range(0, 371, 10):
                    self.sample(t, 0, 0, **{failed: 'down'})
                for t in range(380, 471, 10):
                    self.sample(t, 231, 50)
                self.send.assert_called_once()
                self.assertEqual(self.send.call_args.kwargs['importance'], 'low')
                self.assertEqual(self.saved['confirmed'], 'present')

    def test_failed_outage_push_is_suppressed_during_recovery(self):
        self.saved = {'confirmed': 'present'}
        self.restart()
        self.send.side_effect = TimeoutError
        for t in range(0, 41, 10):
            self.sample(t, 0, 0)
        self.send.side_effect = None
        for t in range(50, 141, 10):
            self.sample(t, 230, 50)
        self.assertEqual([call.kwargs['importance'] for call in self.send.call_args_list], ['high', 'info'])

    def test_missing_samples_report_only_the_supported_reason(self):
        cases = [
            ({'vpn': 'down', 'collector': 'unknown', 'dongle': 'unknown'}, 'VPN check failed'),
            ({'collector': 'down', 'dongle': 'unknown'}, 'Energy collector unavailable'),
            ({'dongle': 'down'}, 'Dongle connection lost'),
            ({'vpn': 'unknown', 'dongle': 'down'}, 'Connection checks unavailable'),
            ({}, 'Inverter readings unavailable'),
        ]
        for flags, title in cases:
            with self.subTest(flags=flags):
                self.send.reset_mock()
                self.saved = {'confirmed': 'present'}
                self.restart()
                for i in range(0, 121, 3):
                    now = START + i
                    probe = healthy(now)
                    probe['checks'].update(flags)
                    self.worker.tick(now, None, probe)
                    self.assertEqual(self.send.call_count, int(i >= 60))
                message = self.send.call_args.kwargs
                self.assertEqual(message['title'], title)
                self.assertEqual(message['importance'], 'low')
                self.assertIn('Grid status unknown.', message['body'])
                self.assertEqual(self.saved['confirmed'], 'present')

    def test_stale_health_never_names_a_failed_vpn(self):
        probe = healthy(START - 46)
        probe['checks']['vpn'] = 'down'
        for i in range(0, 91, 3):
            self.worker.tick(START + i, None, probe)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.kwargs['title'], 'Connection checks unavailable')

    def test_frozen_clock_and_inconsistent_registers_never_report_power_loss(self):
        for title, hz in [('Inverter time unreliable', 0), ('Inverter readings inconsistent', 50)]:
            with self.subTest(title=title):
                self.send.reset_mock()
                self.saved = {'confirmed': 'present'}
                self.restart()
                for i in range(0, 101, 10):
                    now = START + i
                    self.worker.tick(now, Sample(now, 51, 0, hz), healthy(now))
                self.send.assert_called_once()
                self.assertEqual(self.send.call_args.kwargs['title'], title)
                self.assertEqual(self.saved['confirmed'], 'present')

    def test_original_reason_and_id_survive_retry_and_restart(self):
        self.send.side_effect = TimeoutError
        for i in range(0, 61, 10):
            self.sample(i, 0, 0, dongle='down')
        first = self.send.call_args.kwargs
        self.assertEqual(first['title'], 'Dongle connection lost')
        self.restart()
        self.send.side_effect = None
        self.sample(90, 0, 0, vpn='down')
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.send.call_args.kwargs, first)
        legacy = alert_payload(dict(event='monitoring_lost', at=START, id='old'))
        self.assertEqual(legacy['title'], 'Energy monitoring unavailable')

    def test_suspect_rollover_cannot_release_an_outage_retry(self):
        self.saved = {'confirmed': 'present'}
        self.restart()
        self.send.side_effect = TimeoutError
        for t in (0, 10, 20, 30, 40):
            now = START + t
            self.worker.tick(now, Sample(now, t + 10, 0, 0), healthy(now))
        self.send.assert_called_once()
        self.assertEqual(self.worker.pending['next_try'], START + 50)
        self.worker.tick(START + 50, Sample(START + 50, 0, 0, 0), healthy(START + 50))
        self.send.assert_called_once()
