import os
import time


def fake_worker(spec, events, commands, cancel):
    if spec["expected_uid"] == "500":
        os._exit(3)
    if spec["expected_uid"] == "501":
        events.put(
            {
                "type": "step_result",
                "message": "fixture reward confirmed",
                "details": {
                    "step": "stamina_claim",
                    "status": "succeeded",
                    "verified": True,
                    "details": {
                        "target_name": "fixture domain",
                        "cost": 40,
                        "before": 80,
                        "after": 40,
                        "reward_verified": True,
                    },
                },
            }
        )
        events.close()
        events.join_thread()
        os._exit(4)
    events.put({"type": "log", "message": "fixture worker entered"})
    end = time.monotonic() + 0.8
    while time.monotonic() < end:
        if cancel.is_set():
            events.put(
                {
                    "type": "result",
                    "result": {"status": "cancelled", "message": "fixture cancelled"},
                }
            )
            return
        time.sleep(0.03)
    status = "waiting_login" if spec["expected_uid"] == "401" else "succeeded"
    events.put(
        {
            "type": "result",
            "result": {
                "status": status,
                "message": "fixture finished",
                "identity": spec["expected_uid"] or "12345",
            },
        }
    )
