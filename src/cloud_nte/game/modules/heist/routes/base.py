"""Browser task proxy for the GPL-3.0 route adaptation."""

import time

from cloud_nte.runtime.browser import TaskError


class AbortException(TaskError):
    def __init__(self, message):
        super().__init__("heist_route_interrupted", message)


class HeistPath:
    def __init__(self, task):
        self.task = task
        self.exit_state = dict.fromkeys(range(1, 5), False)

    def __getattr__(self, name):
        action = getattr(self.task, name)
        handoff = getattr(self.task, "handoff", None)
        if handoff and handoff.mode == "pending" and name in {
            "sleep", "send_key", "send_key_down", "click", "mouse_down",
            "switch_to_runner", "switch_to_avoider", "switch_to_fighter",
        }:
            async def continue_action(*args, **kwargs):
                await handoff.boundary()
                return await action(*args, **kwargs)
            return continue_action
        return action


class Timer:
    def __init__(self, timeout, **_):
        self.deadline = time.monotonic() + timeout

    def expired(self):
        return self.remaining() <= 0

    def remaining(self):
        return self.deadline - time.monotonic()

    def extend(self, seconds):
        self.deadline += seconds
