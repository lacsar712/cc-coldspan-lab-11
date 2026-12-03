# -*- coding: utf-8 -*-
"""coldspan-11 失败测乙：廊道名册的樊冷箱14 温区灯不得假称匹配。

验收点（lane_svc 温区灯，分开读）：
1. 只有错区旁路/无正式行时，灯不得亮匹配；
2. 夹具把事故状态落账——两笔错温区正式行（旧写口、未凿精确码）——
   名册灯改读“精确码正式集合”后必须判 错配，并带出两边精确码与设定温区；
3. 精确码一致的正式行存在时灯才允许亮 匹配（证明灯不是恒红，只认精确码）；
4. 名册详情读口能对到廊道实挂精确温区码与设定温度。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
from services import lane_svc  # noqa: E402

F11_BOX = "樊冷箱14"
WRONG_LANE = "L-F11-MIS"
RIGHT_LANE = "L-F11-RGT"
BOX_ZONE_CODE = "F11-ZC-FRZ-18"
WRONG_ZONE_CODE = "F11-ZC-CHL-04"
RIGHT_ZONE_CODE = "F11-ZC-FRZ-18"


def _land_legacy_wrong_formal_rows():
    """夹具：复刻旧写口造成的事故落账——两笔错温区正式行，均未凿精确码。"""
    ts = db.now_iso()
    with db.connect() as conn:
        for lot in ("LOT-F11-14-X1", "LOT-F11-14-X2"):
            conn.execute(
                "INSERT INTO intake_lot"
                "(lot_no, box_code, lane_code, product_sku, qty, status, actor, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (lot, F11_BOX, WRONG_LANE, "SKU-FAN14", 14, "正式收货", "legacy-seat", ts, ts),
            )
        conn.commit()


def test_b1_light_not_match_without_formal_set(cs_db):
    light = lane_svc.zone_light_for_box(F11_BOX)
    assert light["box_code"] == F11_BOX
    assert light["match"] is False
    assert light["light"] != "匹配"
    assert light["required_zone_code"] == BOX_ZONE_CODE
    # 没有正式集合时，灯口必须说明为何不匹配
    assert light["reason"]


def test_b2_legacy_wrong_formal_rows_light_flags_mismatch(cs_db):
    _land_legacy_wrong_formal_rows()

    light = lane_svc.zone_light_for_box(F11_BOX)
    assert light["light"] == "错配"
    assert light["match"] is False
    assert light["lane_code"] == WRONG_LANE
    assert light["required_zone_code"] == BOX_ZONE_CODE
    assert light["actual_zone_code"] == WRONG_ZONE_CODE
    # 拒因/灯语必须把两套精确码摆出来，而不是按温区名糊名判等
    assert BOX_ZONE_CODE in light["reason"]
    assert WRONG_ZONE_CODE in light["reason"]

    # 名册灯集合读口：樊冷箱14 在集合里的灯仍是错配，列表不得涂成匹配
    lights = lane_svc.roster_zone_lights()
    hit = [x for x in lights if x["box_code"] == F11_BOX]
    assert hit, "名册温区灯集合应包含樊冷箱14"
    assert all(x["match"] is False and x["light"] != "匹配" for x in hit)


def test_b3_exact_code_formal_row_makes_light_match(cs_db):
    _land_legacy_wrong_formal_rows()
    # 后来在正确温区产生一笔精确码一致的正式行（id 更新，为最新正式集合）
    ts = db.now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO intake_lot"
            "(lot_no, box_code, lane_code, product_sku, qty, status, actor, "
            " zone_code, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("LOT-F11-14-RIGHT", F11_BOX, RIGHT_LANE, "SKU-FAN14", 14, "正式收货",
             "dispatcher-ok", RIGHT_ZONE_CODE, ts, ts),
        )
        conn.commit()

    light = lane_svc.zone_light_for_box(F11_BOX)
    assert light["light"] == "匹配"
    assert light["match"] is True
    assert light["actual_zone_code"] == RIGHT_ZONE_CODE


def test_b4_roster_detail_exposes_exact_zone_code_and_set_temp(cs_db):
    lane = lane_svc.get_by_code(WRONG_LANE)
    assert lane is not None
    assert lane["zone_code"] == WRONG_ZONE_CODE
    assert float(lane["temp_set_c"]) == 4.0
    right = lane_svc.get_by_code(RIGHT_LANE)
    assert right["zone_code"] == RIGHT_ZONE_CODE
    assert float(right["temp_set_c"]) == -18.0
