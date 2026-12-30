"""Claim the observed exhibition income once and verify the pearl balance."""

import asyncio
import re
import time

from cloud_nte.game.common.account_guard import stop_if_account_in_use
from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.screen_recovery import INCOME_PANEL, income_controls
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.daily.leisure import open_leisure
from cloud_nte.runtime.browser import TaskError

TITLE = (0.04, 0.025, 0.12, 0.06)
ASSETS = (0.69, 0.03, 0.09, 0.055)
INCOME_TITLE = (0.07, 0.235, 0.13, 0.055)
PENDING = (0.12, 0.29, 0.105, 0.055)
CLAIM_TITLE = (0.43, 0.25, 0.14, 0.065)
REWARD_TITLE = (0.43, 0.41, 0.14, 0.06)
# The centred single reward sits lower during its entrance animation.
# At 1080p the 53px pearl template extends below the old y=615 cutoff.
REWARD_ICONS = (0.30, 0.49, 0.40, 0.11)


async def amount(game, region, *, fresh=True):
    rx, ry, rw, rh = region
    wide = (
        max(0.0, rx - 0.045),
        max(0.0, ry - 0.01),
        min(1.0 - max(0.0, rx - 0.045), rw + 0.065),
        min(1.0 - max(0.0, ry - 0.01), rh + 0.02),
    )
    last_hits = []
    for attempt in range(4):
        hits = await game.texts(region, fresh=fresh if attempt == 0 else True)
        last_hits = hits
        values = [
            value
            for hit in hits
            if hit.score >= 0.65 and (value := integer_amount(hit.text)) is not None
        ]
        if len(values) == 1:
            return values[0]
        if not hits and attempt >= 1:
            wide_hits = await game.texts(wide, fresh=False)
            last_hits = wide_hits
            wide_values = [
                value
                for hit in wide_hits
                if hit.score >= 0.65
                and rx - 0.01 <= hit.x <= rx + rw + 0.03
                and ry - 0.01 <= hit.y <= ry + rh + 0.01
                and (value := integer_amount(hit.text)) is not None
            ]
            if len(wide_values) == 1:
                return wide_values[0]
        if attempt < 3:
            await asyncio.sleep(0.3)
    if hasattr(game, "capture_evidence"):
        await game.capture_evidence("pearl_amount_unreadable", required=True)
    raise TaskError(
        "pearl_amount_unreadable",
        "珍珠贝数值未可靠识别，停止重复领取",
        details={
            "region": list(region),
            "observed_texts": [h.text for h in last_hits],
        },
    )


async def pearls(game):
    await open_leisure(game, "即刻落槌")
    return await claim_lobby_income(game)


async def _reward_amount(game):
    """An optional cross-check. An unreadable reward must not strand the dialog."""
    try:
        icons = await game.markers("pearl_currency", REWARD_ICONS, fresh=True)
        if len(icons) != 1:
            return None
        icon = icons[0]
        return await amount(game, (icon.x - 0.036, icon.y + 0.029, 0.072, 0.035), fresh=False)
    except TaskError as error:
        if error.code not in {"pearl_amount_unreadable", "resource_missing", "resource_unreadable"}:
            raise
        return None


def _claim_amounts(hits):
    # The right-hand bonus shares its row with a parenthesized capacity.
    # Use the normal amount reader's threshold for that secondary counter.
    values = sorted(
        (h.x, integer_amount(h.text))
        for h in hits
        if 0.47 < h.y < 0.54
        and h.score >= (0.90 if h.x < 0.5 else 0.65)
        and re.fullmatch(r"[0-9,]+", h.text)
    )
    if (
        len(values) == 2
        and values[0][0] < 0.5 < values[1][0]
        and values[0][1]
        and values[1][1] is not None
    ):
        return values[0][1], values[1][1]
    return None


async def _retry_visible_claim(game, original, button):
    """Only an unchanged, still-open two-currency preview can receive one more tap."""
    amounts = _claim_amounts(original)
    previous = getattr(game, "current", None)
    if not amounts or not previous or not previous.video_frames:
        return
    for delay in (0.8, 0.35):
        await asyncio.sleep(delay)
        hits = await game.texts(INCOME_PANEL, fresh=True)
        await stop_if_account_in_use(game, hits)
        frame = game.current
        controls = income_controls(hits)
        if (
            not controls
            or not frame.video_frames
            or frame.video_frames <= previous.video_frames
            or frame.stale
            or frame.after_interruption
            or _claim_amounts(hits) != amounts
            or any(
                re.search("获得|确认|购买|出售|兑换|断线|重连", normalized_text(h.text))
                for h in hits
            )
        ):
            return
        claim = controls["claim"]
        if abs(claim.x - button.x) >= 0.01 or abs(claim.y - button.y) >= 0.01:
            return
        previous = frame
    game.ctx.log("展柜原收益弹窗和两项金额未变，补点一次领取")
    await game.tap(claim.x, claim.y, settle=0.5)


async def claim_lobby_income(game, *, expected_assets=None):
    """Claim from the current lobby, without navigating or starting another module."""
    await game.wait_text("即刻落槌", TITLE)
    await game.wait_text("我的资产", (0.55, 0.03, 0.075, 0.055))
    await game.wait_text("展览柜收益", INCOME_TITLE)
    before = await amount(game, ASSETS)
    if expected_assets is not None and before != expected_assets:
        raise TaskError("pearl_balance_unconfirmed", "领取前资产与竞拍大厅不符，未提交领取")
    pending = await amount(game, PENDING, fresh=False)
    if pending == 0:
        return skip("展览柜暂无可领取珍珠贝", verified=True, pearls_before=before)
    await game.click_text("前往领取", (0.08, 0.415, 0.14, 0.06))
    await game.wait_text("展览柜收益", CLAIM_TITLE)
    # The current panel reads 可领取收益：, and both currency columns carry
    # the same label. Resolve the paired action buttons from one fresh frame.
    controls = None
    for _ in range(4):
        panel = await game.texts(INCOME_PANEL, fresh=True)
        controls = income_controls(panel)
        if controls:
            break
        await asyncio.sleep(0.4)
    if not controls:
        raise TaskError("pearl_panel_unconfirmed", "未确认收益弹窗的领取与取消按钮，未提交领取")
    await game.capture_evidence("pearl_before_claim")
    # No replay from a timeout, a receipt, or a returned lobby.
    button = controls["claim"]
    reward_seen = False
    try:
        await game.tap(button.x, button.y, settle=0.5)
        if expected_assets is not None:
            await _retry_visible_claim(game, panel, button)
        await game.wait_text("获得物品", REWARD_TITLE, timeout=20)
        reward_seen = True
        await game.capture_evidence("pearl_reward")
        awarded = await _reward_amount(game)
        await game.dismiss_reward()
        await game.wait_text("即刻落槌", TITLE)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            after = await amount(game, ASSETS)
            credit = after - before
            # The preview can grow before submission. When the receipt is
            # ambiguous, check the reset on the same lobby frame as the wallet.
            if credit > 0 and (credit == awarded or await amount(game, PENDING, fresh=False) == 0):
                return complete(
                    "已领取展览柜收益并核对珍珠贝到账",
                    pearls_before=before,
                    pearls_after=after,
                    pearls_claimed=credit,
                    verified_by="reward" if credit == awarded else "balance_and_reset",
                )
            await asyncio.sleep(0.4)
        raise TaskError("pearl_balance_unconfirmed", "已出现奖励，但资产变化未一致，停止重复领取")
    except TaskError as error:
        error.details.update(claim_submitted=True, reward_seen=reward_seen, pearls_before=before)
        raise
