# -*- coding: utf-8 -*-
"""coldspan-11 失败测甲：樊冷箱14 进了不匹配温区，收货写口不得落成正式收货。

验收点（intake_svc 收货写口，分开读）：
1. 错温区提交正式收货必须被拒（ValueError 中文拒因，含两边精确温区码）；
2. intake_lot 不得新增樊冷箱14 的正式行（正式行不变多）；
3. 拒因写进收货详情可读口（旁路账册影子 + 旁路指纹集错区条）；
4. 同事务双写两轨，影子账与指纹集联查对账一致；
5. 精确码匹配的正常正式收货仍可写入且精确码凿进快照列。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pytest  # noqa: E402

import db  # noqa: E402
from services import intake_svc  # noqa: E402

F11_BOX = "樊冷箱14"
WRONG_LANE = "L-F11-MIS"      # 实挂 +4℃ 冷藏精确码
RIGHT_LANE = "L-F11-RGT"      # 实挂 -18℃ 冷冻精确码
BOX_ZONE_CODE = "F11-ZC-FRZ-18"   # 樊冷箱14 箱面冷链快照精确码
WRONG_ZONE_CODE = "F11-ZC-CHL-04" # 错廊实挂精确码


def _formal_count(box_code: str = F11_BOX) -> int:
    with db.connect() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM intake_lot WHERE box_code=? AND status='正式收货'",
                (box_code,),
            ).fetchone()["c"]
        )


def _all_intake_count(box_code: str = F11_BOX) -> int:
    with db.connect() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM intake_lot WHERE box_code=?", (box_code,)
            ).fetchone()["c"]
        )


def _wrong_formal_rows():
    with db.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT id, lot_no, lane_code, status, zone_code FROM intake_lot "
                "WHERE box_code=? AND status='正式收货'",
                (F11_BOX,),
            ).fetchall()
        ]


def test_a1_mismatch_formal_rejected_and_no_formal_row(cs_db):
    assert _formal_count() == 0
    payload = {
        "lot_no": "LOT-F11-A1",
        "box_code": F11_BOX,
        "lane_code": WRONG_LANE,
        "product_sku": "SKU-FAN14",
        "qty": 14,
        "status": "正式收货",
        "zone_code": BOX_ZONE_CODE,
        "seat": "席甲",
    }
    with pytest.raises(ValueError) as exc:
        intake_svc.create_item(payload, "dispatcher-甲")
    reason = str(exc.value)
    assert "温区" in reason
    # 拒因必须点出精确码错配（不再是糊名/模糊比对）
    assert BOX_ZONE_CODE in reason
    assert WRONG_ZONE_CODE in reason or "缺失" in reason
    # 错温区不落正式：正式行数仍为 0，intake_lot 全表也没有该箱新行
    assert _formal_count() == 0
    assert _all_intake_count() == 0
    assert _wrong_formal_rows() == []


def test_a2_rejection_reason_readable_in_receiving_detail(cs_db):
    payload = {
        "lot_no": "LOT-F11-A2",
        "box_code": F11_BOX,
        "lane_code": WRONG_LANE,
        "product_sku": "SKU-FAN14",
        "qty": 14,
        "status": "正式收货",
        "zone_code": BOX_ZONE_CODE,
    }
    try:
        intake_svc.create_item(payload, "dispatcher-乙")
    except ValueError as e:
        reason = str(e)
    else:  # pragma: no cover - 红灯期旧写口会直接成功
        pytest.fail("错温区正式收货必须被拒")

    fingerprints = intake_svc.list_bypass_fingerprints(box_code=F11_BOX)
    assert len(fingerprints) == 1
    fp = fingerprints[0]
    assert fp["fingerprint"]
    assert fp["box_code"] == F11_BOX
    assert fp["lane_code"] == WRONG_LANE
    assert fp["box_zone_code"] == BOX_ZONE_CODE
    assert fp["lane_zone_code"] == WRONG_ZONE_CODE
    assert "错配" in fp["reason"] or "温区" in fp["reason"]

    shadows = intake_svc.list_bypass_ledger(box_code=F11_BOX)
    assert len(shadows) == 1
    shadow = shadows[0]
    # 收货详情读口：按影子 id 读拒因，与提交时拿到的拒因一致
    detail = intake_svc.get_bypass_shadow(shadow["id"])
    assert detail is not None
    assert detail["reason"] == reason
    assert detail["fingerprint"] == fp["fingerprint"]
    assert detail["status"] in ("错区旁路", "错区条") or "旁路" in str(detail.get("track", ""))


def test_a3_two_seat_attempts_dual_write_reconcile_balanced(cs_db):
    """两席各试一次错区收货：账册两笔影子，指纹集同一错区条 hit_count=2，对账平衡。"""
    for seat, lot in (("席甲", "LOT-F11-A3A"), ("席乙", "LOT-F11-A3B")):
        with pytest.raises(ValueError):
            intake_svc.create_item(
                {
                    "lot_no": lot,
                    "box_code": F11_BOX,
                    "lane_code": WRONG_LANE,
                    "product_sku": "SKU-FAN14",
                    "qty": 14,
                    "status": "正式收货",
                    "zone_code": BOX_ZONE_CODE,
                    "seat": seat,
                },
                f"dispatcher-{seat}",
            )

    assert _formal_count() == 0
    shadows = intake_svc.list_bypass_ledger(box_code=F11_BOX)
    assert len(shadows) == 2
    fingerprints = intake_svc.list_bypass_fingerprints(box_code=F11_BOX)
    assert len(fingerprints) == 1
    fp = fingerprints[0]
    assert fp["hit_count"] == 2

    recon = intake_svc.reconcile_shadows()
    row = next(r for r in recon["rows"] if r["fingerprint"] == fp["fingerprint"])
    assert row["ledger_count"] == 2
    assert row["fingerprint_hit_count"] == 2
    assert row["balanced"] is True
    assert recon["balanced"] is True


def test_a4_exact_code_match_accepted_and_code_carved(cs_db):
    item = intake_svc.create_item(
        {
            "lot_no": "LOT-F11-OK1",
            "box_code": F11_BOX,
            "lane_code": RIGHT_LANE,
            "product_sku": "SKU-FAN14",
            "qty": 14,
            "status": "正式收货",
            "zone_code": BOX_ZONE_CODE,
        },
        "dispatcher-ok",
    )
    assert item["status"] == "正式收货"
    assert item["zone_code"] == BOX_ZONE_CODE  # 精确温区码凿进冷链快照/收货表
    assert _formal_count() == 1
    # 匹配成功不产生旁路影子
    assert intake_svc.list_bypass_ledger(box_code=F11_BOX) == []
    assert intake_svc.list_bypass_fingerprints(box_code=F11_BOX) == []


def test_a5_formal_receive_without_exact_code_is_rejected(cs_db):
    with pytest.raises(ValueError):
        intake_svc.create_item(
            {
                "lot_no": "LOT-F11-NOCODE",
                "box_code": "BOX-无码箱",
                "lane_code": RIGHT_LANE,
                "product_sku": "SKU-X",
                "qty": 1,
                "status": "正式收货",
            },
            "dispatcher-x",
        )
    assert _formal_count("BOX-无码箱") == 0
