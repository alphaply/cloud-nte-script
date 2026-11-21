"""Recognized dialog exits shared by independently entered task modules."""

import re

from cloud_nte.game.common.account_guard import stop_if_account_in_use
from cloud_nte.game.common.visual import normalized_text

INCOME_PANEL = (0.2, 0.22, 0.6, 0.56)


def income_controls(hits):
    """Use a title, income label and paired buttons from the same frame."""
    strong = [h for h in hits if h.score >= 0.85]
    titles = [h for h in strong if normalized_text(h.text) == "展览柜收益"]
    labels = [h for h in strong if re.fullmatch(r"可领取收益[:：]?", normalized_text(h.text))]
    claims = [h for h in strong if normalized_text(h.text) == "领取"]
    cancels = [h for h in strong if normalized_text(h.text) == "取消"]
    if len(titles) != 1 or not labels or len(claims) != 1 or len(cancels) != 1:
        return None
    claim, cancel, title = claims[0], cancels[0], titles[0]
    if not (0.25 < cancel.x < 0.5 < claim.x < 0.75 and abs(cancel.y - claim.y) < 0.04):
        return None
    if not (title.y < min(h.y for h in labels) < claim.y and 0.6 < claim.y < 0.82):
        return None
    return {"claim": claim, "cancel": cancel}


async def close_known_dialog(game):
    hits = await game.texts(INCOME_PANEL)
    await stop_if_account_in_use(game, hits)
    controls = income_controls(hits)
    if controls:
        game.ctx.emit(
            {
                "type": "task_phase",
                "message": "关闭展览柜收益弹窗，返回主界面",
                "details": {"phase": "recovering", "screen": "exhibition_income"},
            }
        )
        cancel = controls["cancel"]
        await game.tap(cancel.x, cancel.y, settle=0.8)
        return "exhibition_income"
    return None
