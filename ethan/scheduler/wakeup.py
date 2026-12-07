"""Bound idle waits so wall-clock schedules recover promptly after sleep."""
from apscheduler.schedulers.background import BackgroundScheduler


class WakefulBackgroundScheduler(BackgroundScheduler):
    """Recheck jobs every 30 seconds without polling any model or task body."""

    MAX_IDLE_WAIT = 30.0

    def _process_jobs(self):
        wait_seconds = super()._process_jobs()
        if wait_seconds is None:
            return self.MAX_IDLE_WAIT
        return min(wait_seconds, self.MAX_IDLE_WAIT)
