# -*- coding: utf-8 -*-
"""coldspan-11 樊冷箱14 温区错配场景：精确温区码常量与幂等夹具播种。

工程形态（已拍板）：
- 精确温区码凿进冷链快照表 cold_chain_snapshot 与廊道名册 lane_zone.zone_code；
- 收货口只认精确码集合，错配立时拒回刷；
- 错区影子同事务双写中转旁路账册 bypass_ledger 与旁路指纹集 bypass_fingerprint；
- 廊道占用锁归属 excursion_svc（lane_occupation）。

本模块只放场景常量/夹具，不承载任何服务写口逻辑——三个红口仍分属
intake_svc / lane_svc / excursion_svc，禁止单点救齐。
"""
from __future__ import annotations

from typing import Any

from db import connect, now_iso

F11_BOX = "樊冷箱14"
F11_LOT = "LOT-F11-14"

# 樊冷箱14 箱面冷链快照的权威精确温区码：-18℃ 深冻。
BOX_ZONE_CODE = "F11-ZC-FRZ-18"
BOX_ZONE_NAME = "F11深冻温区(-18℃)"
BOX_TEMP_TARGET_C = -18.0

# 事故错廊：物理实挂 +4℃ 冷藏精确码，两席把樊冷箱14 收进这里。
WRONG_LANE = "L-F11-MIS"
WRONG_LANE_NAME = "F11错配冷藏廊"
WRONG_ZONE_CODE = "F11-ZC-CHL-04"
WRONG_TEMP_SET_C = 4.0

# 正确温区廊：与箱面精确码一致。
RIGHT_LANE = "L-F11-RGT"
RIGHT_LANE_NAME = "F11深冻廊"
RIGHT_ZONE_CODE = "F11-ZC-FRZ-18"
RIGHT_TEMP_SET_C = -18.0

CORRIDOR_KEY_WRONG = f"{WRONG_LANE}@{WRONG_ZONE_CODE}"

SCENE_LANES = [
    {
        "lane_code": WRONG_LANE,
        "zone_name": WRONG_LANE_NAME,
        "temp_set_c": WRONG_TEMP_SET_C,
        "zone_code": WRONG_ZONE_CODE,
        "status": "启用",
        "note": "coldspan-11 樊冷箱14 误入的错温区廊道（+4℃冷藏码）",
    },
    {
        "lane_code": RIGHT_LANE,
        "zone_name": RIGHT_LANE_NAME,
        "temp_set_c": RIGHT_TEMP_SET_C,
        "zone_code": RIGHT_ZONE_CODE,
        "status": "启用",
        "note": "coldspan-11 樊冷箱14 精确码对应的正式深冻廊（-18℃）",
    },
]


def seed_f11_scene(actor: str = "f11-fixture") -> dict[str, Any]:
    """幂等播种 F11 场景：两条带精确码的廊道 + 樊冷箱14 冷链快照。

    不写任何 intake_lot 正式行——事故两笔正式行由复现/测试夹具制造，
    修复后的收货口也不可能再写错区正式行。
    """
    ts = now_iso()
    with connect() as conn:
        for lane in SCENE_LANES:
            existing = conn.execute(
                "SELECT id FROM lane_zone WHERE lane_code=?", (lane["lane_code"],)
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE lane_zone SET zone_name=?, temp_set_c=?, zone_code=?, "
                    "status=?, note=?, updated_at=? WHERE lane_code=?",
                    (
                        lane["zone_name"], lane["temp_set_c"], lane["zone_code"],
                        lane["status"], lane["note"], ts, lane["lane_code"],
                    ),
                )
            else:
                conn.execute(
                    "INSERT INTO lane_zone"
                    "(lane_code, zone_name, temp_set_c, zone_code, status, note, "
                    " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (
                        lane["lane_code"], lane["zone_name"], lane["temp_set_c"],
                        lane["zone_code"], lane["status"], lane["note"], ts, ts,
                    ),
                )
        snap = conn.execute(
            "SELECT id FROM cold_chain_snapshot WHERE box_code=?", (F11_BOX,)
        ).fetchone()
        if snap:
            conn.execute(
                "UPDATE cold_chain_snapshot SET lot_no=?, zone_code=?, zone_name=?, "
                "temp_target_c=?, source=?, snapshot_at=?, updated_at=? WHERE box_code=?",
                (
                    F11_LOT, BOX_ZONE_CODE, BOX_ZONE_NAME, BOX_TEMP_TARGET_C,
                    "箱面冷链快照精确码", ts, ts, F11_BOX,
                ),
            )
        else:
            conn.execute(
                "INSERT INTO cold_chain_snapshot"
                "(box_code, lot_no, zone_code, zone_name, temp_target_c, source, "
                " snapshot_at, actor, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    F11_BOX, F11_LOT, BOX_ZONE_CODE, BOX_ZONE_NAME, BOX_TEMP_TARGET_C,
                    "箱面冷链快照精确码", ts, actor, ts, ts,
                ),
            )
        conn.commit()
    return {
        "box_code": F11_BOX,
        "box_zone_code": BOX_ZONE_CODE,
        "wrong_lane": WRONG_LANE,
        "wrong_zone_code": WRONG_ZONE_CODE,
        "right_lane": RIGHT_LANE,
        "right_zone_code": RIGHT_ZONE_CODE,
        "corridor_key_wrong": CORRIDOR_KEY_WRONG,
    }


def scene_summary() -> dict[str, Any]:
    return {
        "label": "coldspan-11",
        "box": F11_BOX,
        "required_zone_code": BOX_ZONE_CODE,
        "wrong": {"lane_code": WRONG_LANE, "zone_code": WRONG_ZONE_CODE,
                  "temp_set_c": WRONG_TEMP_SET_C},
        "right": {"lane_code": RIGHT_LANE, "zone_code": RIGHT_ZONE_CODE,
                  "temp_set_c": RIGHT_TEMP_SET_C},
    }
