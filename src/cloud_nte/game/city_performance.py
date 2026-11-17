"""Settlement stars from observed 1080p anchors; measured cycle estimates."""

import math


def read_stars(frame, centers):
    import cv2

    pixels = cv2.resize(frame.pixels, (1920, 1080), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    result = []
    for x, y in centers:
        crop = hsv[y - 8 : y + 8, x - 8 : x + 8]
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
    cost = sum(costs) / len(costs) if costs else 6
    count = math.ceil(700 / cost)
    return {
        "rounds": count,
        "minutes": round(count * seconds / 60, 1),
        "average_cycle_seconds": round(seconds, 1),
        "cost_per_round": cost,
        "cost_measured": bool(costs),
        "samples": len(measured),
        "basis": "实测三星轮耗时；零活力测试按每轮 6 活力估算，未计入收益"
        if not costs
        else "按已确认三星轮的消耗和完整循环耗时估算",
    }
