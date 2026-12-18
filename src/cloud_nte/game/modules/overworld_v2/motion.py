"""Measure walking and camera input on the actual cloud video stream."""

import asyncio
import json
import time

import cv2
import numpy as np

from cloud_nte.game.modules.overworld.overworld_field import cone_bearing, cone_ring, minimap
from cloud_nte.game.modules.overworld.overworld_navigation import reference
from cloud_nte.game.modules.overworld_v2.vision import (
    detect_wanted_state,
    read_party_vitality,
    road_geometry,
    scenery_shift,
)
from cloud_nte.runtime.browser import TaskError


def cone_change(before, after):
    a, b = [cone_ring(minimap(frame)) for frame in (before, after)]
    background = np.minimum(a, b)
    old, new = cone_bearing(a, background), cone_bearing(b, background)
    if old is not None and new is not None:
        return round((new-old+180) % 360 - 180, 2)


def walking_expansion(before, after):
    """Estimate outward motion on both road shoulders, masking the avatar and fixed HUD."""
    gray = [cv2.cvtColor(cv2.resize(f, (768, 432)), cv2.COLOR_BGR2GRAY) for f in (before, after)]
    detector = cv2.SIFT_create(nfeatures=2200, contrastThreshold=.018)
    mask = np.zeros_like(gray[0])
    mask[85:340, 50:696] = 255
    mask[141:340, 323:447] = mask[:125, :115] = 0
    (a, da), (b, db) = [detector.detectAndCompute(f, mask) for f in gray]
    if da is None or db is None or len(db) < 2:
        return None
    pairs = [(a[m.queryIdx].pt, b[m.trainIdx].pt)
             for m, n in cv2.BFMatcher().knnMatch(da, db, k=2) if m.distance < .76*n.distance]
    if len(pairs) < 6:
        return None
    source, target = [np.ascontiguousarray(v) for v in np.float32(pairs).transpose(1, 0, 2)]
    affine, inliers = cv2.estimateAffinePartial2D(source, target, ransacReprojThreshold=2.1)
    if affine is None:
        return None
    landmarks = source[inliers.ravel().astype(bool)]
    if len(landmarks) < 6 or len(np.unique(landmarks//70, axis=0)) < 3 or np.ptp(landmarks[:,0]) < 80:
        return None
    return round(float(np.linalg.norm(affine[0,:2])-1), 5)


async def probe(game, turn, log):
    ctl = game.browser.input
    token = time.time_ns()
    path = game.ctx.artifact_dir / f"camera-motion-{token}.json"
    result = {"passed": False, "steps": [], "report": path.name}
    def save():
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    async def safe_frame():
        frame = await game.frame(fresh=True)
        px = reference(frame)
        if detect_wanted_state(px).active or read_party_vitality(px).active_slot != 1:
            raise TaskError("motion_unsafe", "探针需要零星、1 号位步行画面")
        return frame

    try:
        initial = reference(await safe_frame())
        if road_geometry(initial) is None:
            raise TaskError("motion_no_road", "未确认公路，停止探针")
        view = "third_person"
        for method in ("relative", "sweep"):
            game.police_motion_method = method
            complete = True
            for group in (1, 2):
                for key, sign in (("left", -1), ("right", 1), ("w", 1), ("s", -1)):
                    before = await safe_frame()
                    label = f"motion_{token}_{len(result['steps'])}"
                    prior = await game.capture_evidence(label+"_before", frame=before, required=True)
                    yaw = key in ("left", "right")
                    if yaw:
                        await turn(game, sign*15)
                    else:
                        await ctl.hold(key, 1.)
                    await log(game, f"{view} {method} 第 {group} 组 {key} 输入已发送，等待画面")
                    await asyncio.sleep(.32)
                    after = await safe_frame()
                    a, b = reference(before), reference(after)
                    measure = scenery_shift(a,b) if yaw else walking_expansion(a,b)
                    cone = cone_change(a,b) if yaw else None
                    ok = measure is not None and measure*sign*(-1 if yaw else 1) >= (.018 if yaw else .004)
                    if yaw and cone is not None and 4 < abs(cone) < 80 and cone*sign < 0:
                        ok = False
                    evidence = await game.capture_evidence(label+"_after", frame=after, required=True)
                    result["steps"].append(dict(view=view, method=method, group=group, key=key,
                                                measure=measure, cone=cone, passed=bool(ok),
                                                before=prior, after=evidence))
                    save()
                    await log(game, f"{key} {'画面已确认移动' if ok else '画面未确认移动'}，测量值 {measure}")
                    if not ok:
                        complete = False
                        if key != "w":
                            break
                if not complete:
                    break
            if complete:
                result.update(passed=True, view=view, method=method)
                game.browser.police_motion_profile = {"view": view, "method": method}
                return result
        raise TaskError("motion_unverified", "第三人称未通过连续两组输入验证")
    finally:
        save()
        await ctl.release()
