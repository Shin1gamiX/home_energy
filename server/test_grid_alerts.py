import unittest

from grid_alerts import Detector, PHONE_MESSAGES, Sample


START = 1_800_000_000


def health(now, **overrides):
    checks = {'vpn': 'up', 'dongle': 'up', 'collector': 'up'}
    checks.update(overrides)
    return {'checked_at': now, 'checks': checks}


def poll(detector, offset, voltage, frequency):
    now = START + offset
    return detector.update(now, Sample(now, now, voltage, frequency), health(now))


def run_polls(detector, offsets, voltage, frequency):
    events = []
    for offset in offsets:
        event = poll(detector, offset, voltage, frequency)
        if event is not None:
            events.append((offset, event))
    return events


class GridAlertTests(unittest.TestCase):
    def established_grid(self):
        detector = Detector()
        self.assertEqual(run_polls(detector, range(0, 81, 10), 231, 50), [])
        self.assertEqual(detector.confirmed, 'present')
        return detector

    def test_loss_then_restoration_send_once_after_confirmation(self):
        detector = self.established_grid()
        self.assertEqual(run_polls(detector, range(90, 221, 10), 0, 0), [(110, 'grid_lost')])
        self.assertEqual(detector.confirmed, 'absent')
        self.assertEqual(
            run_polls(detector, range(230, 361, 10), 230, 50), [(260, 'grid_restored')]
        )
        self.assertEqual(detector.confirmed, 'present')

    def test_grid_time_boundaries_with_healthy_probes(self):
        detector = self.established_grid()
        self.assertEqual(run_polls(detector, (90, 97, 104), 0, 0), [])
        self.assertEqual(poll(detector, 105, 0, 0), 'grid_lost')
        self.assertEqual(run_polls(detector, (110, 125, 139), 230, 50), [])
        self.assertEqual(poll(detector, 140, 230, 50), 'grid_restored')

    def test_monitoring_time_boundary_and_deduplication(self):
        detector = self.established_grid()
        for offset in (90, 120, 149):
            self.assertIsNone(detector.update(START + offset, None, None))
        self.assertEqual(detector.update(START + 150, None, None), 'monitoring_lost')
        self.assertIsNone(detector.update(START + 210, None, None))
        self.assertEqual(detector.confirmed, 'present')

    def test_short_loss_and_partial_voltage_or_frequency_have_no_grid_alert(self):
        for voltage, frequency in ((0, 50), (231, 0), (150, 50)):
            with self.subTest(voltage=voltage, frequency=frequency):
                detector = self.established_grid()
                self.assertEqual(run_polls(detector, (90, 97, 104), 0, 0), [])
                self.assertEqual(run_polls(detector, range(110, 161, 10), voltage, frequency), [])
                self.assertEqual(run_polls(detector, range(170, 241, 10), 231, 50), [])
                self.assertEqual(detector.confirmed, 'present')

    def test_vpn_or_dongle_disconnect_with_zeroes_only_warns_about_monitoring(self):
        for failed in ('vpn', 'dongle'):
            with self.subTest(failed=failed):
                detector = self.established_grid()
                events = []
                for offset in range(90, 601, 10):
                    now = START + offset
                    sample = Sample(now, now, 0, 0)
                    event = detector.update(now, sample, health(now, **{failed: 'down'}))
                    if event is not None:
                        events.append((offset, event))
                self.assertEqual(events, [(150, 'monitoring_lost')])
                self.assertEqual(detector.confirmed, 'present')
                self.assertEqual(run_polls(detector, range(610, 721, 10), 231, 50), [])

    def test_missing_telemetry_and_absent_grids_after_gap(self):
        detector = self.established_grid()
        events = []
        # A hole in History, such as a VPN outage, has no grid samples at all.
        for offset in range(90, 551, 10):
            now = START + offset
            event = detector.update(now, None, health(now))
            if event is not None:
                events.append(event)
        self.assertEqual(events, ['monitoring_lost'])
        self.assertEqual(detector.confirmed, 'present')
        self.assertEqual(
            run_polls(detector, range(560, 671, 10), 0, 0), [(580, 'grid_lost_gap')]
        )

    def test_repeated_acquisition_or_frozen_device_clock_cannot_confirm_loss(self):
        for frozen in ('both', 'acquisition', 'device_clock'):
            with self.subTest(frozen=frozen):
                detector = self.established_grid()
                events = []
                for offset in range(90, 551, 10):
                    now = START + offset
                    acquired = START + 90 if frozen in ('both', 'acquisition') else now
                    clock = START + 90 if frozen in ('both', 'device_clock') else now
                    event = detector.update(now, Sample(acquired, clock, 0, 0), health(now))
                    if event is not None:
                        events.append(event)
                self.assertEqual(events, ['monitoring_lost'])
                self.assertEqual(detector.confirmed, 'present')

    def test_stale_health_or_unknown_check_suppresses_zero_readings(self):
        for issue in ('stale', 'unknown', 'missing'):
            with self.subTest(issue=issue):
                detector = self.established_grid()
                for offset in range(90, 241, 10):
                    now = START + offset
                    checks = health(START - 600) if issue == 'stale' else health(now)
                    if issue == 'unknown':
                        checks['checks']['vpn'] = 'unknown'
                    elif issue == 'missing':
                        checks['checks'].pop('collector')
                    event = detector.update(now, Sample(now, now, 0, 0), checks)
                    self.assertEqual(event, 'monitoring_lost' if offset == 150 else None)
                self.assertEqual(detector.confirmed, 'present')

    def test_two_samples_far_apart_do_not_confirm_loss(self):
        detector = self.established_grid()
        self.assertIsNone(poll(detector, 90, 0, 0))
        self.assertIsNone(poll(detector, 125, 0, 0))
        self.assertEqual(detector.confirmed, 'present')

    def test_disconnect_cancels_a_partly_confirmed_outage(self):
        detector = self.established_grid()
        self.assertEqual(run_polls(detector, (90, 97, 104), 0, 0), [])
        now = START + 105
        self.assertIsNone(detector.update(now, None, health(now, dongle='down')))
        self.assertEqual(run_polls(detector, (110, 117, 124), 0, 0), [])
        self.assertEqual(detector.confirmed, 'present')
        self.assertEqual(poll(detector, 125, 0, 0), 'grid_lost_gap')

    def test_phone_cannot_receive_restoration_while_telemetry_is_down(self):
        detector = Detector(confirmed='absent')
        for offset in range(0, 151, 10):
            now = START + offset
            event = detector.update(now, Sample(now, now, 230, 50), health(now, vpn='down'))
            self.assertEqual(event, 'monitoring_lost' if offset == 60 else None)
        self.assertEqual(detector.confirmed, 'absent')
        self.assertEqual(run_polls(detector, range(160, 271, 10), 230, 50), [(190, 'grid_restored')])

    def test_restart_after_loss_reports_only_confirmed_restoration(self):
        detector = Detector(confirmed='absent', monitoring_alerted=False)
        self.assertEqual(run_polls(detector, range(0, 71, 10), 0, 0), [])
        self.assertEqual(run_polls(detector, range(80, 181, 10), 230, 50), [(110, 'grid_restored')])

    def test_restart_does_not_repeat_a_monitoring_alert(self):
        detector = Detector(confirmed='present', monitoring_alerted=True)
        for offset in range(0, 451, 10):
            now = START + offset
            self.assertIsNone(detector.update(now, None, health(now, vpn='down')))
        self.assertEqual(run_polls(detector, range(460, 551, 10), 230, 50), [])

    def test_first_start_mid_outage_silently_establishes_a_baseline(self):
        detector = Detector()
        self.assertEqual(run_polls(detector, range(0, 91, 10), 0, 0), [])
        self.assertEqual(detector.confirmed, 'absent')

    def test_battery_reserve_is_not_an_alert_input(self):
        self.assertEqual({name: message[0] for name, message in PHONE_MESSAGES.items()}, {
            'grid_lost': 'high', 'grid_lost_gap': 'high',
            'grid_restored': 'info', 'monitoring_lost': 'low',
        })
        detector = self.established_grid()
        events = run_polls(detector, range(90, 721, 10), 0, 0)
        self.assertEqual([event for _, event in events], ['grid_lost'])

    def test_loss_needs_a_healthy_probe_after_candidate_began(self):
        detector = self.established_grid()
        for offset in range(90, 121, 10):
            now = START + offset
            self.assertIsNone(detector.update(now, Sample(now, now, 0, 0), health(START + 89)))
        self.assertEqual(detector.confirmed, 'present')
        self.assertEqual(poll(detector, 130, 0, 0), 'grid_lost')

    def test_unavailable_register_is_never_numeric_zero(self):
        for invalid in (None, 'unavailable', 'unknown', False, float('nan')):
            with self.subTest(invalid=invalid):
                detector = self.established_grid()
                self.assertEqual(run_polls(detector, range(90, 181, 10), 0, invalid),
                                 [(150, 'monitoring_lost')])
                self.assertEqual(run_polls(detector, range(190, 281, 10), invalid, 0), [])
                self.assertEqual(detector.confirmed, 'present')

    def test_intermediate_ticks_cannot_add_votes_or_interrupt_normal_polls(self):
        detector = Detector()
        events = []
        for offset in range(0, 250, 5):
            now = START + offset
            acquired = START + offset // 10 * 10
            check = health(START + offset // 30 * 30)
            grid = (0, 0) if 100 <= offset < 160 else (230, 50)
            sample = Sample(acquired, (86330 + acquired - START) % 86400, *grid)
            event = detector.update(now, sample, check)
            self.assertTrue(detector.reliable)
            if event:
                events.append((offset, event))
        self.assertEqual(events, [(120, 'grid_lost'), (190, 'grid_restored')])

    def test_duplicate_clock_conflict_or_clock_jump_cancels_pending_loss(self):
        for advance in (0, -180, 3600):
            with self.subTest(advance=advance):
                detector = self.established_grid()
                self.assertEqual(run_polls(detector, (90, 97, 104), 0, 0), [])
                now = START + 105
                sample = Sample(now, START + 104 + advance, 230, 50)
                self.assertIsNone(detector.update(now, sample, health(now)))
                self.assertFalse(detector.reliable)
                self.assertIsNone(detector.candidate)
                self.assertIsNone(poll(detector, 120, 0, 0))
                self.assertEqual(detector.confirmed, 'present')

    def test_pending_loss_cannot_use_delayed_pre_disconnect_poll(self):
        detector = self.established_grid()
        self.assertIsNone(detector.update(START + 100, None, health(START + 100, vpn='down')))
        delayed = Sample(START + 90, START + 90, 0, 0)
        self.assertIsNone(detector.update(START + 105, delayed, health(START + 105)))
        self.assertFalse(detector.reliable)
        self.assertIsNone(detector.candidate)
        self.assertEqual(run_polls(detector, (110, 120, 130, 140), 0, 0), [(130, 'grid_lost_gap')])

    def test_contradictory_registers_trigger_monitoring_but_brownout_is_measured(self):
        for volts, hz in ((0, 50), (230, 0)):
            with self.subTest(volts=volts, hz=hz):
                detector = self.established_grid()
                events = run_polls(detector, range(90, 501, 10), volts, hz)
                self.assertEqual(events, [(150, 'monitoring_lost')])
                self.assertFalse(detector.reliable)
                self.assertIsNone(detector.candidate)
        detector = self.established_grid()
        self.assertEqual(run_polls(detector, range(90, 501, 10), 150, 50), [])
        self.assertTrue(detector.reliable)
        self.assertIsNone(detector.candidate)

    def test_intermittent_polls_do_not_suppress_or_rearm_monitoring_alert(self):
        detector = self.established_grid()
        events = []
        for offset in range(90, 800, 10):
            now = START + offset
            sample = Sample(now, now, 230, 50) if offset % 120 == 0 else None
            event = detector.update(now, sample, health(now))
            if event:
                events.append((offset, event))
        self.assertEqual(events, [(150, 'monitoring_lost')])
        self.assertEqual(run_polls(detector, range(800, 841, 10), 230, 50), [])
        self.assertFalse(detector.monitoring_alerted)
        self.assertEqual(run_polls(detector, range(850, 1201, 10), 230, 0), [(910, 'monitoring_lost')])


class MinuteBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.detector = Detector(confirmed='present')

    def tick(self, offset, clock, volts=230, hz=50, **checks):
        now = START + offset
        sample = Sample(now, clock, volts, hz) if clock is not None else None
        return self.detector.update(now, sample, health(now, **checks))

    def test_back_to_back_bad_minute_fields_cause_no_warning(self):
        # Two consecutive minute boundaries with a stale minute field.
        first = 12 * 3600
        for offset, clock in [(0, 50), (10, 0), (23, 73), (30, 80), (40, 90),
                              (53, 103), (60, 110), (70, 60), (80, 130), (93, 143)]:
            self.assertIsNone(self.tick(offset, first + clock))
            self.assertIsNone(self.detector.unavailable_since)
        self.assertEqual(self.detector.confirmed, 'present')
        self.assertTrue(self.detector.reliable)

    def test_suspect_votes_are_excluded_even_when_read_repeatedly(self):
        for offset in (-40, -30, -20, -10):
            self.tick(offset, 40 + offset)
        self.tick(0, 40, 0, 0)
        self.tick(10, 50, 0, 0)
        self.assertIsNone(self.tick(20, 0, 0, 0))
        held = Sample(START + 20, 0, 0, 0)
        for t in (23, 26, 29):
            self.assertIsNone(self.detector.update(START + t, held, health(START + t)))
            self.assertIsNone(self.detector.candidate)
        self.assertIsNone(self.tick(30, 70, 0, 0))
        self.assertIsNone(self.tick(40, 80, 0, 0))
        self.assertEqual(self.tick(45, 85, 0, 0), 'grid_lost')
        self.assertIsNone(self.tick(50, 90))
        self.assertIsNone(self.tick(65, 105))
        self.assertEqual(self.tick(80, 120), 'grid_restored')

    def test_midnight_and_hour_rollover(self):
        for minute, after in ((3540, 3610), (86340, 10)):
            with self.subTest(minute=minute):
                self.detector = Detector(confirmed='present')
                self.tick(0, minute + 50)
                self.tick(10, minute)
                self.assertIsNone(self.tick(20, after))
                self.assertTrue(self.detector.reliable)
                self.assertIsNone(self.detector.unavailable_since)

    def test_frozen_zero_second_or_missing_next_poll_still_warns_at_60s(self):
        for clock in (0, None):
            with self.subTest(clock=clock):
                self.detector = Detector(confirmed='present')
                self.tick(0, 50)
                self.tick(10, 0, 0, 0)
                for t in (20, 30, 40, 50, 60, 69):
                    self.assertIsNone(self.tick(t, clock, 0, 0))
                    self.assertFalse(self.detector.reliable)
                self.assertEqual(self.tick(70, clock, 0, 0), 'monitoring_lost')
                self.assertEqual(self.detector.monitoring_reason, 'readings' if clock is None else 'clock')
                self.assertEqual(self.detector.confirmed, 'present')

    def test_communication_failure_or_contradiction_cancels_rollover(self):
        for failed in ('vpn', 'dongle', 'collector'):
            with self.subTest(failed=failed):
                self.detector = Detector(confirmed='present')
                self.tick(0, 50)
                self.tick(10, 0)
                self.assertIsNone(self.tick(20, 70, 0, 0, **{failed: 'down'}))
                self.assertFalse(self.detector.reliable)
                self.assertEqual(self.tick(70, None, **{failed: 'down'}), 'monitoring_lost')
                self.assertEqual(self.detector.monitoring_reason, failed)
        self.detector = Detector(confirmed='present')
        self.tick(0, 50)
        self.tick(10, 0, 0, 50)
        self.assertFalse(self.detector.reliable)

    def test_only_one_specific_minute_error_can_be_held(self):
        for offset, clock in [(10, 1), (2, 0), (10, 50), (10, 120), (10, 3600)]:
            with self.subTest(offset=offset, clock=clock):
                self.detector = Detector(confirmed='present')
                self.tick(0, 50)
                self.tick(offset, clock, 0, 0)
                self.assertFalse(self.detector.reliable)
        for offset, clock in [(9, 59), (20, 59), (20, 60), (20, 131), (40, 90)]:
            with self.subTest(offset=offset, clock=clock):
                self.detector = Detector(confirmed='present')
                self.tick(0, 50)
                self.tick(10, 0)
                self.tick(offset, clock, 0, 0)
                self.assertFalse(self.detector.reliable)
                self.assertIsNone(self.detector.candidate)


if __name__ == '__main__':
    unittest.main()
