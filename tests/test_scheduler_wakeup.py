"""No real jobs, databases, models or OS sleep are needed for these tests."""
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest.mock import patch

import pytest
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.base import STATE_STOPPED

from ethan.scheduler.wakeup import WakefulBackgroundScheduler


@pytest.mark.parametrize("original,expected", [(None, 30), (36000, 30), (30, 30), (1, 1), (0, 0)])
def test_wait_is_bounded(original, expected):
    scheduler = WakefulBackgroundScheduler()
    with patch.object(BackgroundScheduler, "_process_jobs", return_value=original):
        assert scheduler._process_jobs() == expected


def test_normal_loop_preserves_immediate_event_wakeup():
    scheduler = WakefulBackgroundScheduler()
    fired = Event()
    try:
        scheduler.start(paused=True)
        scheduler.add_job(fired.set, "date", run_date=datetime.now(timezone.utc))
        scheduler.resume()
        assert fired.wait(3), "resume/add must not wait for the 30-second cap"
    finally:
        scheduler.shutdown()
    assert scheduler.state == STATE_STOPPED
    assert scheduler._thread is None


def test_shutdown_wakes_long_wait():
    scheduler = WakefulBackgroundScheduler()
    scheduler.start()
    scheduler.add_job(lambda: None, "date", run_date=datetime.now(timezone.utc) + timedelta(days=1))
    scheduler.shutdown()
    assert scheduler._thread is None


def test_wall_clock_jump_rechecks_due_job_and_keeps_paused_job():
    scheduler = WakefulBackgroundScheduler(timezone=timezone.utc)
    fired = Event()
    now = datetime.now(timezone.utc)
    # Fake only the wait: emulate resuming from sleep with a wall-clock jump.
    class SleepEvent:
        def __init__(self):
            self.waits = []
            self.clock = now

        def wait(self, timeout):
            self.waits.append(timeout)
            if len(self.waits) == 1:
                return True  # startup wakeup
            if len(self.waits) == 2:
                self.clock = now + timedelta(hours=2)
                return False
            scheduler.state = STATE_STOPPED
            return True

        def clear(self):
            pass

        def set(self):
            pass

    event = SleepEvent()
    with patch.object(scheduler, "_main_loop"):
        scheduler.start()
    try:
        scheduler.add_job(fired.set, "date", id="due", run_date=now + timedelta(hours=2), misfire_grace_time=None)
        scheduler.add_job(lambda: None, "date", id="paused", run_date=now + timedelta(hours=1))
        scheduler.pause_job("paused")
        scheduler._event = event
        class Clock:
            @staticmethod
            def now(tz):
                return event.clock
        with patch("apscheduler.schedulers.base.datetime", Clock):
            WakefulBackgroundScheduler._main_loop(scheduler)
        assert event.waits[1] == 30
        assert fired.wait(3)
        from apscheduler.schedulers.base import STATE_RUNNING
        scheduler.state = STATE_RUNNING  # inspect the live jobstore after fake loop exit
        assert scheduler.get_job("due") is None
        assert scheduler.get_job("paused").next_run_time is None
    finally:
        # The fake loop stopped the state, but executors still need cleanup.
        from apscheduler.schedulers.base import STATE_RUNNING
        scheduler.state = STATE_RUNNING
        scheduler.shutdown()
