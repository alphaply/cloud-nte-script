"""The 4,200-card activity cap covers exactly the remaining limited inventory."""

from pathlib import Path

from cloud_nte.game.common.event_store import EventStore, Offer, StoreResult, near, retry_frames
from cloud_nte.game.common.visual import FULL
from cloud_nte.game.modules.anomaly_chess.vision import CARD_LIMIT, earned_cards

STORE = EventStore(
    title="竞逐商店",
    currency="炫光卡牌",
    icon=Path(__file__).with_name("card.png"),
    offers=(
        Offer("环石", 20, 35, bundle=30),
        Offer("捏造骰子", 2, 200, aliases=("捏造般子",)),
        Offer("方斯", 14, 25, bundle=10000),
        Offer("浮冰影券", 3, 100),
        Offer("特级猎人攻略", 60, 10),
        Offer("混沌染剂", 60, 10),
        Offer("扩容核心", 70, 8, bundle=2),
        Offer("异构单元", 30, 8, bundle=3),
        Offer("甲硬币", 90, 5, bundle=5000),
    ),
)


async def redeem_completed_store(game) -> StoreResult:
    async for _ in retry_frames():
        hits = await game.texts(FULL, fresh=True)
        if (
            earned_cards(hits) == CARD_LIMIT == STORE.total_cost
            and "异象竞逐" in near(hits, (831, 93), 95, 25)
            and STORE.title in near(hits, (240, 453), 68, 16)
        ):
            await game.tap(240 / 960, 431 / 540, settle=1.5)
            return await STORE.redeem_all(game)
    return StoreResult(pending="活动入口或累计卡牌未确认，保留库存")
