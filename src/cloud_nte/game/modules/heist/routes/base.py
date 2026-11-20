"""Browser task proxy for the GPL-3.0 route adaptation."""

import time

from cloud_nte.browser import TaskError


class AbortException(TaskError):
    def __init__(self, message):
        super().__init__("heist_route_interrupted", message)


class HeistPath:
    def __init__(self, task):
        self.task = task
        self.exit_state = dict.fromkeys(range(1, 5), False)

    def __getattr__(self, name):
        return getattr(self.task, name)


class Timer:
    def __init__(self, timeout, **_):
        self.deadline = time.monotonic() + timeout

    def expired(self):
        return self.remaining() <= 0

    def remaining(self):
        return self.deadline - time.monotonic()

    def extend(self, seconds):
        self.deadline += seconds
