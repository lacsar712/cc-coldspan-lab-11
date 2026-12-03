# -*- coding: utf-8 -*-
"""coldspan-11 争用失败测：同一廊道键被两席同时写入错区占用。

验收点（excursion_svc 廊道占用锁，分开读）：
- 两席线程在屏障后并发 claim 同一廊道键 + 同一箱；
- 旧实现无锁无唯一约束时两笔占用都成功（假绿/重复落账）；
- 修复后原子唯一锁：恰好一笔 占用中 成功，另一笔收到 OccupationConflict；
- 占用名册里同一廊道键只有一笔活跃占用，且冲突拒因可读。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pytest  # noqa: E402

from services import excursion_svc  # noqa: E402

F11_BOX = "樊冷箱14"
WRONG_LANE = "L-F11-MIS"
WRONG_ZONE_CODE = "F11-ZC-CHL-04"
CORRIDOR_KEY = f"{WRONG_LANE}@{WRONG_ZONE_CODE}"


def test_c1_concurrent_same_corridor_key_only_one_occupation(cs_db):
    claim = getattr(excursion_svc, "claim_corridor_occupation", None)
    assert callable(claim), "excursion_svc 必须提供廊道占用锁写口 claim_corridor_occupation"
    conflict_cls = getattr(excursion_svc, "OccupationConflict", None)
    assert conflict_cls is not None, "excursion_svc 必须定义 OccupationConflict"

    barrier = threading.Barrier(2)
    outcomes: list[tuple[str, str]] = []
    out_lock = threading.Lock()

    def seat(seat_name: str) -> None:
        barrier.wait(timeout=10)
        try:
            occ = claim(
                occ_key=CORRIDOR_KEY,
                lane_code=WRONG_LANE,
                zone_code=WRONG_ZONE_CODE,
                box_code=F11_BOX,
                fingerprint="F11FP-CONTENTION",
                actor=f"dispatcher-{seat_name}",
                seat=f"席{seat_name}",
            )
            with out_lock:
                outcomes.append(("ok", f"id={occ['id']}"))
        except conflict_cls as e:  # type: ignore[misc]
            with out_lock:
                outcomes.append(("conflict", str(e)))
        except Exception as e:  # 任何其它异常都算争用处理失败
            with out_lock:
                outcomes.append(("error", f"{type(e).__name__}: {e}"))

    t1 = threading.Thread(target=seat, args=("甲",), name="f11-seat-a")
    t2 = threading.Thread(target=seat, args=("乙",), name="f11-seat-b")
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)
    assert not t1.is_alive() and not t2.is_alive(), "并发占用线程超时"

    oks = [o for o in outcomes if o[0] == "ok"]
    conflicts = [o for o in outcomes if o[0] == "conflict"]
    errors = [o for o in outcomes if o[0] == "error"]
    assert errors == [], f"并发占用出现非冲突异常: {errors}"
    assert len(oks) == 1, f"应恰好一笔占用成功，实际 outcomes={outcomes}"
    assert len(conflicts) == 1, f"应恰好一笔冲突被拒，实际 outcomes={outcomes}"
    assert "同一廊道" in conflicts[0][1] or "占用" in conflicts[0][1]

    active = [
        o
        for o in excursion_svc.list_occupations(occ_key=CORRIDOR_KEY)
        if o.get("status") == "占用中"
    ]
    assert len(active) == 1, f"同一廊道键只允许一笔活跃占用，实际 {active}"
    assert active[0]["box_code"] == F11_BOX
    assert active[0]["occ_key"] == CORRIDOR_KEY


def test_c2_sequential_duplicate_claim_also_rejected(cs_db):
    claim = excursion_svc.claim_corridor_occupation
    first = claim(
        occ_key=CORRIDOR_KEY,
        lane_code=WRONG_LANE,
        zone_code=WRONG_ZONE_CODE,
        box_code=F11_BOX,
        actor="dispatcher-甲",
        seat="席甲",
    )
    assert first["status"] == "占用中"
    with pytest.raises(excursion_svc.OccupationConflict):
        claim(
            occ_key=CORRIDOR_KEY,
            lane_code=WRONG_LANE,
            zone_code=WRONG_ZONE_CODE,
            box_code=F11_BOX,
            actor="dispatcher-乙",
            seat="席乙",
        )
    occs = excursion_svc.list_occupations(occ_key=CORRIDOR_KEY)
    assert len(occs) == 1
