"""North-up training-ground coordinates shared by the planner and account history."""

from dataclasses import dataclass


@dataclass(frozen=True)
class PatrolStop:
    name: str
    point: tuple[float, float]


def atlas(x, y):
    """Translate the north-up reference map's camp square into world-map fractions."""
    return ((x - 41) / 618, (y - 38) / 618)


GATE = atlas(362, 647)
NE_BRIDGE = atlas(533, 147)
CENTRAL_SOUTH = atlas(398, 432)
CENTRAL_EAST = atlas(421, 315)
CENTRAL_NORTHWEST = atlas(300, 277)
CENTRAL_WEST = atlas(285, 411)
NORTH_TURN = atlas(408, 121)
SOUTHWEST_CAMP = atlas(143, 562)
SOUTHWEST_FORK = atlas(230, 497)
SOUTHWEST_STREET = atlas(120, 487)
SECTORS = (
    (PatrolStop("南门岗哨", atlas(343, 608)),),
    (PatrolStop("东侧桥头", atlas(548,479)), PatrolStop("东岸弯道", atlas(583,343)),
     PatrolStop("东北桥", NE_BRIDGE)),
    (PatrolStop("中央东街北口", CENTRAL_EAST), PatrolStop("中央南街东端", CENTRAL_SOUTH),
     PatrolStop("中央院区", atlas(320,452)), PatrolStop("院区西北路口", CENTRAL_NORTHWEST)),
    (PatrolStop("北环东弯", NORTH_TURN), PatrolStop("北侧环路", atlas(302,96)),
     PatrolStop("西北林道", atlas(116,132))),
    (PatrolStop("西侧营道", atlas(80,433)), PatrolStop("西南营房", SOUTHWEST_CAMP),
     PatrolStop("西南岔口", SOUTHWEST_FORK), PatrolStop("西南营道", SOUTHWEST_STREET)),
)
STOPS = tuple(stop for sector in SECTORS for stop in sector)
