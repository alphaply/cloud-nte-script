"""Settlement stars from observed 1080p anchors; measured cycle estimates."""

import math


def single_vitality_icon(frame):
    """Gold bolt with a pink/blue orbit in the otherwise plain claim cost row."""
    import cv2

    height, width = frame.pixels.shape[:2]
    strip = frame.pixels[
        round(870 * height / 1080) : round(930 * height / 1080),
        round(1010 * width / 1920) : round(1310 * width / 1920),
    ]
    h, s, v = cv2.split(cv2.cvtColor(cv2.resize(strip, (300, 60)), cv2.COLOR_BGR2HSV))
    gold = (h >= 16) & (h <= 40) & (s > 65) & (v >= 185)
    pink = (h >= 135) & (h <= 178) & (s > 60) & (v > 130)
    blue = (h >= 80) & (h < 135) & (s > 40) & (v > 120)
    return (
        gold[:, 150:185].sum() > 65
        and pink[:, 140:175].sum() > 30
        and blue[:, 165:195].sum() > 10
        and (gold | pink | blue)[:, :135].sum() + (gold | pink | blue)[:, 195:].sum() < 25
    )


def read_stars(frame, centers):
    import cv2

    # Scale the three 1080p samples, not the entire frame on every poll.
    height, width = frame.pixels.shape[:2]
    result = []
    for x, y in centers:
        pixels = frame.pixels[
            round((y - 8) * height / 1080) : round((y + 8) * height / 1080),
            round((x - 8) * width / 1920) : round((x + 8) * width / 1920),
        ]
        crop = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
        gold = (
            (crop[:, :, 0] >= 15)
            & (crop[:, :, 0] <= 40)
            & (crop[:, :, 1] >= 120)
            & (crop[:, :, 2] >= 160)
        ).mean()
        gray = ((crop[:, :, 1] < 40) & (crop[:, :, 2] > 70)).mean()
        if gold > 0.65:
            result.append(True)
        elif gray > 0.65:
            result.append(False)
        else:
            return None
    if result != sorted(result, reverse=True):
        return None
    return sum(result)


def settlement_stars(frame):
    return read_stars(frame, [(x, 295) for x in (910, 960, 1010)])


def business_stars(frame):
    return read_stars(frame, [(1828, y) for y in (185, 249, 312)])


def estimate_700(rounds):
    measured = [r for r in rounds if r.get("stars") == 3 and r.get("cycle_seconds", 0) > 0]
    if not measured:
        return None
    seconds = sum(r["cycle_seconds"] for r in measured) / len(measured)
    costs = [
        r["cost"] for r in measured if r.get("cost", 0) > 0 and not r.get("zero_vitality_probe")
    ]
    cost = sum(costs) / len(costs) if costs else 18
    count = math.ceil(700 / cost)
    return {
        "rounds": count,
        "minutes": round(count * seconds / 60, 1),
        "average_cycle_seconds": round(seconds, 1),
        "cost_per_round": cost,
        "cost_measured": bool(costs),
        "samples": len(measured),
        "basis": "实测三星轮耗时；零活力测试按普通每轮 18 活力估算，未计入收益"
        if not costs
        else "按已确认三星轮的消耗和完整循环耗时估算",
    }
