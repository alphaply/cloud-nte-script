"""Survey the proposed police-car circuit in the retained inspection session."""

from time import time_ns

from cloud_nte.game.common.party import prepare_combat_party
from cloud_nte.game.modules.overworld.overworld_field import minimap
from cloud_nte.game.modules.overworld.overworld_landmarks import GATE, atlas
from cloud_nte.game.modules.overworld.overworld_minimap import minimap_position
from cloud_nte.game.modules.overworld.overworld_navigation import (
    DRIVE_HELP,
    INTERACT,
    clear_quest,
    phone_gate,
    reference,
)
from cloud_nte.runtime.browser import TaskError

# Survey bends in the project's north-up atlas pixels. Keep interior bends
# explicit: shortest-path routing on the walking graph skips the barrack rows.
MAIN_ROUTE = (
    ("西南营房", "road", (
        (354, 621), (361, 608), (331, 600), (318, 554), (317, 517),
        (290, 507), (254, 493), (227, 494), (231, 534), (234, 567),
        (227, 581), (187, 584), (157, 598),
    )),
    ("西侧营道", "road", (
        (142, 565), (131, 540), (126, 519), (113, 501), (101, 497),
        (84, 494), (73, 484), (73, 454), (82, 421), (88, 382),
    )),
    ("西北外环", "road", (
        (84, 363), (86, 345), (93, 327), (92, 314), (80, 287),
        (76, 268), (76, 240), (82, 220), (99, 197), (107, 176),
        (111, 147),
    )),
    ("北环高点", "road", (
        (136, 139), (161, 129), (195, 121), (224, 113), (260, 107),
        (297, 101), (334, 96), (356, 95),
    )),
    ("北侧过河口", "road", (
        (386, 99), (402, 105), (409, 115), (409, 126), (402, 136),
        (384, 152), (366, 168), (363, 183), (363, 195), (371, 201),
        (388, 200), (406, 195),
    )),
    ("东北岸", "crossing_survey", (
        (431, 193), (459, 191), (484, 185), (501, 185),
    )),
    ("东岸弯道", "road", (
        (515, 185), (534, 190), (546, 197), (558, 211), (570, 233),
        (581, 255), (596, 281), (603, 312), (606, 344), (606, 359),
    )),
    ("东南桥头", "road", (
        (601, 374), (596, 404), (584, 429), (570, 451), (558, 468),
        (547, 476),
    )),
    ("中央南入口", "road", (
        (516, 477), (478, 477), (444, 483), (412, 489), (394, 495),
        (371, 509), (351, 515), (336, 512), (321, 505), (319, 483),
        (319, 463),
    )),
    ("中央东南排", "courtyard", (
        (340, 462), (358, 450), (379, 437), (393, 435), (411, 441),
        (432, 452),
    )),
    ("中央东北角", "courtyard", (
        (423, 433), (413, 412), (413, 400), (428, 383), (446, 371),
        (455, 362), (455, 341), (453, 318), (438, 306), (419, 289),
        (409, 273), (400, 263),
    )),
    ("中央西北角", "courtyard", (
        (383, 261), (373, 258), (345, 258), (323, 259), (311, 262),
        (299, 275), (287, 263), (276, 257), (264, 259), (254, 269),
    )),
    ("中央西排", "courtyard", (
        (253, 282), (254, 311), (254, 337), (252, 357), (252, 378),
        (253, 388), (263, 399), (281, 401), (302, 402),
    )),
    ("中央内院", "courtyard", (
        (306, 391), (311, 378), (314, 364), (324, 355), (341, 353),
        (358, 356), (367, 362), (370, 374), (359, 382), (343, 389),
    )),
)

NORTHWEST_EXTENSION = (
    ("中央内街北口", "courtyard", (
        (356, 385), (371, 377), (380, 366), (387, 347), (390, 335),
        (396, 326), (398, 312), (397, 296), (388, 292), (354, 292),
        (337, 291), (319, 284), (304, 274), (291, 259),
    )),
    ("西北内侧末点", "road", (
        (284, 246), (278, 228), (272, 222), (263, 220), (239, 221),
        (216, 221), (206, 224), (201, 232), (203, 242), (211, 255),
        (220, 266), (216, 271), (192, 271), (165, 276), (141, 279),
        (131, 278), (129, 270), (129, 255), (133, 236), (136, 219),
        (143, 207),
    )),
)


def survey_route(*, include_northwest=False):
    itinerary = MAIN_ROUTE + NORTHWEST_EXTENSION if include_northwest else MAIN_ROUTE
    start_name, start_point = "南门", GATE
    legs = []
    for end_name, terrain, bends in itinerary:
        points = [start_point, *(atlas(x, y) for x, y in bends)]
        legs.append({"from": start_name, "to": end_name, "terrain": terrain, "points": points})
        start_name, start_point = end_name, points[-1]
    return legs


async def survey(game, command):
    stage = command.get("stage")
    if stage == "plan":
        return {"legs": survey_route(include_northwest=command.get("include_northwest") is True)}
    if stage == "prepare":
        try:
            try:
                await clear_quest(game)
                party = await prepare_combat_party(game, 5)
                if party["slot"] != 5:
                    raise TaskError("police_party_unknown", "未确认已启用第 5 队")
                if await phone_gate(game) != "active":
                    raise TaskError("police_phone_locked", "请先激活演训场南侧电话亭")
                return {"party": party, "arrival": "南侧电话亭"}
            finally:
                await game.browser.input.release()
        except TaskError as error:
            error.details["stage"] = stage
            error.details["evidence"] = await game.capture_evidence("police_prepare", required=True)
            raise
    if stage not in ("flag", "wanted", "boarding", "driving", "tutorial", "returned"):
        raise ValueError("未知的警车路线采样阶段")

    # Use the same frame for the saved evidence, OCR and minimap estimate.
    frame = await game.frame(fresh=True)
    evidence = await game.capture_evidence(f"police_{stage}_{time_ns()}", fresh=False, required=True)
    observations = {"stage": stage, "evidence": evidence}
    if stage in ("boarding", "driving"):
        observations["interactions"] = [h.text for h in await game.texts(INTERACT)]
        observations["vehicle_controls"] = [h.text for h in await game.texts(DRIVE_HELP)]
    if stage == "driving":
        observations["candidate_position"] = minimap_position(minimap(reference(frame)))
    return observations
