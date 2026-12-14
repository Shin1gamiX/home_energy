"""Classify grid transitions from verified acquisitions. This module has no sender."""
from dataclasses import dataclass
from math import isfinite


LOSS_SECONDS = 15
RESTORE_SECONDS = 30
MONITORING_SECONDS = 60
MAX_SAMPLE_AGE = 25
MAX_HEALTH_AGE = 45  # The independent probe runs every 30 seconds.
MAX_CLOCK_DRIFT = 15  # Allow for variable polling and Recorder latency.
ROLLOVER_TOLERANCE = 3  # Observed minute-boundary errors were within 2 s.
MONITORING_REARM_SECONDS = 30
MIN_POLLS = 3


# Only these events have phone messages. Battery reserve alerts are disabled.
PHONE_MESSAGES = {
    'grid_lost': ('high', 'Grid power lost', 'Grid input is absent at the inverter.'),
    'grid_lost_gap': ('high', 'Grid power currently absent',
                      'Grid input is absent after monitoring resumed. Its start time is unknown.'),
    'grid_restored': ('info', 'Grid power restored', 'Grid input is stable again.'),
    'monitoring_lost': ('low', 'Energy monitoring unavailable', 'Grid status unknown.'),
}

# Use the observation at confirmation time. A failed check cannot prove the root cause.
MONITORING_MESSAGES = {
    'vpn': ('VPN check failed', 'The router was unreachable over the VPN.'),
    'collector': ('Energy collector unavailable', 'Home Assistant was not listening for the dongle.'),
    'dongle': ('Dongle connection lost', 'The router responded, but the dongle was disconnected.'),
    'checks': ('Connection checks unavailable', 'No reliable connection check was available.'),
    'readings': ('Inverter readings unavailable', 'Connection checks passed, but fresh readings were missing.'),
    'clock': ('Inverter time unreliable', 'The inverter clock stalled or jumped unexpectedly.'),
    'inconsistent': ('Inverter readings inconsistent', 'Grid voltage and frequency gave conflicting signals.'),
}


def number(value):
    return type(value) in (float, int) and isfinite(value)


def fresh(stamp, now, limit):
    return number(stamp) and 0 <= now - stamp <= limit


def connection_issue(health, now):
    if not isinstance(health, dict) or not fresh(health.get('checked_at'), now, MAX_HEALTH_AGE):
        return 'checks'
    checks = health.get('checks')
    if not isinstance(checks, dict):
        return 'checks'
    # Downstream checks are meaningful only when their prerequisites passed.
    for name in ('vpn', 'collector', 'dongle'):
        if checks.get(name) != 'up':
            return name if checks.get(name) == 'down' else 'checks'
    return None


@dataclass(frozen=True)
class Sample:
    """V and Hz must come from this successful poll, never from carried-forward entities.

    acquired_at is the local acquisition time. device_clock is the inverter clock
    in seconds and is used only to establish progression, not wall-clock accuracy.
    """
    acquired_at: float
    device_clock: float
    voltage: float
    frequency: float

    def valid(self, now):
        return (fresh(self.acquired_at, now, MAX_SAMPLE_AGE) and number(self.device_clock)
                and self.device_clock >= 0
                and number(self.voltage) and 0 <= self.voltage <= 400
                and number(self.frequency) and 0 <= self.frequency <= 100)

    def clock_advanced(self, previous):
        elapsed = self.acquired_at - previous.acquired_at
        advance = self.device_clock - previous.device_clock
        if advance < 0 and previous.device_clock < 86400:
            # EyeBond reports local time of day. A small roll through midnight is valid.
            advance += 86400
        return advance > 0 and (elapsed > MAX_SAMPLE_AGE or abs(advance - elapsed) <= MAX_CLOCK_DRIFT)

    def stale_minute(self, previous):
        """EyeBond can briefly report HH:MM:00 with the previous minute's digits."""
        elapsed = self.acquired_at - previous.acquired_at
        seconds = previous.device_clock % 60
        return (previous.device_clock < 86400 and seconds >= 40
                and self.device_clock == previous.device_clock - seconds
                and abs(elapsed - (60 - seconds)) <= ROLLOVER_TOLERANCE)

    def confirms_rollover(self, previous, held):
        # Compare with the last trusted clock, including through midnight.
        elapsed = self.acquired_at - previous.acquired_at
        advance = (self.device_clock - previous.device_clock) % 86400
        return (self.acquired_at > held.acquired_at and elapsed <= MAX_SAMPLE_AGE
                and advance > 60 - previous.device_clock % 60
                and abs(advance - elapsed) <= ROLLOVER_TOLERANCE)

    def grid_state(self):
        if self.voltage == 0 and self.frequency == 0:
            return 'absent'
        # A conservative recovery band around the site's nominal 230 V / 50 Hz.
        if 207 <= self.voltage <= 253 and 49 <= self.frequency <= 51:
            return 'present'
        return None


class Detector:
    """Pass the latest timestamped sample on every tick, or None on a read failure.

    After a restart, restore the last confirmed state and monitoring-alert flag.
    Pending transitions always start over. Returns at most one event per tick.
    """
    def __init__(self, confirmed=None, monitoring_alerted=False):
        if confirmed not in (None, 'present', 'absent'):
            raise ValueError('Unknown confirmed grid state')
        self.confirmed = confirmed
        self.monitoring_alerted = monitoring_alerted
        self.gap = confirmed is not None
        self.reliable = False
        self.last = None
        self._rollover = None
        self.monitoring_reason = None
        self._blocked_through = None
        self.unavailable_since = None
        self.healthy_since = None
        self._reset_candidate()

    def _reset_candidate(self):
        self.candidate = None
        self.since = None
        self.count = 0

    def _unavailable(self, now, reason):
        self._reset_candidate()
        self.reliable = False
        self.gap = True
        self.healthy_since = None
        if self.unavailable_since is None:
            # An unresolved rollover must not extend the monitoring timeout.
            self.unavailable_since = self._rollover[1] if self._rollover else now
        self._rollover = None
        if not self.monitoring_alerted and now - self.unavailable_since >= MONITORING_SECONDS:
            self.monitoring_alerted = True
            self.monitoring_reason = reason
            return 'monitoring_lost'
        return None

    def update(self, now, sample, health):
        issue = connection_issue(health, now)
        if issue or sample is None or not sample.valid(now):
            self._blocked_through = now
            return self._unavailable(now, issue or 'readings')
        # A healthy probe must not allow a queued pre-disconnect sample to vote.
        if self._blocked_through is not None and sample.acquired_at <= self._blocked_through:
            return self._unavailable(now, 'readings')
        if (sample.voltage == 0) != (sample.frequency == 0):
            return self._unavailable(now, 'inconsistent')
        if self._rollover:
            held, _ = self._rollover
            if sample == held:
                return None  # The worker can see the same poll several times.
            if not sample.confirms_rollover(self.last, held):
                if sample.acquired_at > held.acquired_at:
                    self.last = sample
                return self._unavailable(now, 'clock')
            self._rollover = None
        if sample == self.last:
            if self.reliable:
                return None
            return self._unavailable(now, 'clock')
        if self.last is not None:
            if sample.acquired_at <= self.last.acquired_at:
                return self._unavailable(now, 'readings')
            if not sample.clock_advanced(self.last):
                if self.reliable and sample.stale_minute(self.last):
                    # No vote, retry or new grid decision until a new poll corroborates it.
                    self._rollover = (sample, now)
                    self._reset_candidate()
                    return None
                # Reset ordering on a device reboot, clock correction or frozen register.
                self.last = sample
                return self._unavailable(now, 'clock')
            if sample.acquired_at - self.last.acquired_at > MAX_SAMPLE_AGE:
                self.gap = True
                self.healthy_since = None
                self._reset_candidate()
        self.last = sample
        # A measured brownout can be reliable telemetry without establishing
        # either complete grid loss or a normal restored supply.
        self.reliable = True
        if self.healthy_since is None:
            self.healthy_since = sample.acquired_at
        if sample.acquired_at - self.healthy_since >= MONITORING_REARM_SECONDS:
            self.unavailable_since = None
            self.monitoring_alerted = False
            self.monitoring_reason = None

        state = sample.grid_state()
        if state is None:
            self._reset_candidate()
            return None
        if state != self.candidate:
            self.candidate = state
            self.since = sample.acquired_at
            self.count = 0
        self.count += 1
        seconds = LOSS_SECONDS if state == 'absent' else RESTORE_SECONDS
        if (self.count < MIN_POLLS or sample.acquired_at - self.since < seconds
                or health['checked_at'] <= self.since):
            return None
        previous, after_gap = self.confirmed, self.gap
        self.confirmed, self.gap = state, False
        if previous is None or state == previous:
            return None
        if state == 'absent':
            return 'grid_lost_gap' if after_gap else 'grid_lost'
        return 'grid_restored'
