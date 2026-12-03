# -*- coding: utf-8 -*-
"""冷链跨段 · 到件收货服务。

coldspan-11：收货写口只认精确温区码集合。错温区正式收货立时拒回刷，
错区影子在同一事务内双写「中转旁路账册 bypass_ledger」与
「旁路指纹集 bypass_fingerprint」；收货屏改读旁路指纹集错区条与拒因。
"""
from __future__ import annotations

import hashlib
import uuid
from typing import Any

from db import audit, connect, now_iso


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


class TempZoneMismatch(ValueError):
    """精确温区码错配：正式收货被拒，错区影子已入旁路账册。"""

    def __init__(
        self,
        reason: str,
        *,
        fingerprint: str | None = None,
        shadow: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.fingerprint = fingerprint
        self.shadow = shadow


def mismatch_fingerprint(
    box_code: str,
    lane_code: str,
    lane_zone_code: str,
    box_zone_code: str,
) -> str:
    """错配集合的确定性指纹：只由箱号/廊道键/两边精确码决定，与席位、批号无关。"""
    raw = "|".join(
        [
            str(box_code or "").strip(),
            str(lane_code or "").strip(),
            str(lane_zone_code or "").strip(),
            str(box_zone_code or "").strip(),
        ]
    )
    return "F11FP-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16].upper()


def _verify_formal_zone(data: dict[str, Any]) -> dict[str, Any]:
    """核对精确温区码：返回判定所需的全部快照行。不写库。"""
    box_code = str(data.get("box_code") or "").strip()
    lane_code = str(data.get("lane_code") or "").strip()
    payload_code = str(data.get("zone_code") or "").strip()
    with connect() as conn:
        lane = conn.execute(
            "SELECT * FROM lane_zone WHERE lane_code=?", (lane_code,)
        ).fetchone()
        if lane is None:
            raise ValueError(f"廊道 {lane_code} 不存在，无法核对精确温区码，禁止正式收货")
        snap = conn.execute(
            "SELECT * FROM cold_chain_snapshot WHERE box_code=?", (box_code,)
        ).fetchone()
        lane_map = dict(lane)
        snap_map = dict(snap) if snap else None
    actual_code = str(lane_map.get("zone_code") or "").strip()
    required_code = payload_code or str((snap_map or {}).get("zone_code") or "").strip()
    if not required_code:
        raise ValueError(
            f"箱 {box_code} 缺少精确温区码（箱面冷链快照码/收货核对码均为空）；"
            "收货口只认精确码那一套，禁止正式收货"
        )
    return {
        "box_code": box_code,
        "lane_code": lane_code,
        "required_code": required_code,
        "actual_code": actual_code,
        "lane": lane_map,
        "snapshot": snap_map,
        "matched": required_code == actual_code,
    }


def _dual_write_bypass(
    conn: Any,
    *,
    verdict: dict[str, Any],
    lot_no: str,
    actor: str,
    seat: str,
    reason: str,
    fingerprint: str,
) -> dict[str, dict[str, Any]]:
    """同一事务双写两轨：旁路账册影子逐笔 + 指纹集错区条 upsert 计数。"""
    ts = now_iso()
    lane = verdict["lane"]
    snap = verdict.get("snapshot") or {}
    shadow_no = f"SH-{fingerprint.removeprefix('F11FP-')[:12]}-{uuid.uuid4().hex[:6]}"
    cur = conn.execute(
        "INSERT INTO bypass_ledger ("
        "shadow_no, fingerprint, box_code, lot_no, lane_code, lane_zone_code, "
        "box_zone_code, temp_set_c, temp_target_c, reason, track, actor, seat, "
        "status, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            shadow_no,
            fingerprint,
            verdict["box_code"],
            lot_no,
            verdict["lane_code"],
            verdict["actual_code"],
            verdict["required_code"],
            lane.get("temp_set_c"),
            snap.get("temp_target_c"),
            reason,
            "中转旁路账册",
            actor,
            seat,
            "错区旁路",
            ts,
            ts,
        ),
    )
    ledger_id = int(cur.lastrowid)
    conn.execute(
        "INSERT INTO bypass_fingerprint ("
        "fingerprint, box_code, lane_code, lane_zone_code, box_zone_code, reason, "
        "status, hit_count, first_seen_at, last_seen_at, last_ledger_id, "
        "created_at, updated_at) "
        "VALUES (?,?,?,?,?,?, '错区条', 1, ?, ?, ?, ?, ?) "
        "ON CONFLICT(fingerprint) DO UPDATE SET "
        "hit_count=hit_count+1, reason=excluded.reason, "
        "last_seen_at=excluded.last_seen_at, last_ledger_id=excluded.last_ledger_id, "
        "updated_at=excluded.updated_at",
        (
            fingerprint,
            verdict["box_code"],
            verdict["lane_code"],
            verdict["actual_code"],
            verdict["required_code"],
            reason,
            ts,
            ts,
            ledger_id,
            ts,
            ts,
        ),
    )
    shadow = dict(
        conn.execute("SELECT * FROM bypass_ledger WHERE id=?", (ledger_id,)).fetchone()
    )
    fp_row = dict(
        conn.execute(
            "SELECT * FROM bypass_fingerprint WHERE fingerprint=?", (fingerprint,)
        ).fetchone()
    )
    return {"shadow": shadow, "fingerprint": fp_row}


def receive_formal(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    """收货口正式收货写口：精确码核对 → 匹配才写正式；错配拒回刷并双写旁路。"""
    data = dict(payload or {})
    data.setdefault("actor", actor)
    data.setdefault("created_at", now_iso())
    data.setdefault("updated_at", now_iso())
    box_code = str(data.get("box_code") or "").strip()
    lane_code = str(data.get("lane_code") or "").strip()
    lot_no = str(data.get("lot_no") or "").strip()
    seat = str(data.get("seat") or actor or "")
    verdict = _verify_formal_zone(data)

    if not verdict["matched"]:
        reason = (
            f"温区码错配：{box_code} 箱面精确码「{verdict['required_code']}」"
            f"与廊道 {lane_code} 实挂精确码「{verdict['actual_code'] or '缺失'}」不一致"
            f"（廊道设定 {verdict['lane'].get('temp_set_c')}℃），"
            "禁止正式收货；错区影子已转中转旁路账册"
        )
        fingerprint = mismatch_fingerprint(
            box_code, lane_code, verdict["actual_code"], verdict["required_code"]
        )
        with connect() as conn:
            written = _dual_write_bypass(
                conn,
                verdict=verdict,
                lot_no=lot_no,
                actor=actor,
                seat=seat,
                reason=reason,
                fingerprint=fingerprint,
            )
            conn.commit()
        audit(
            "bypass_ledger",
            written["shadow"]["id"],
            "zone_mismatch_shadow",
            reason,
            actor,
        )
        raise TempZoneMismatch(
            reason,
            fingerprint=fingerprint,
            shadow=written["shadow"],
        )

    # 精确码一致：把权威码凿进收货快照行，走正式写入。
    data["zone_code"] = verdict["required_code"]
    return _insert_intake_row(data, actor)


def list_bypass_fingerprints(
    box_code: str | None = None, limit: int = 200
) -> list[dict[str, Any]]:
    """收货屏读口：旁路指纹集错区条（同错配集合折叠为一条，带命中次数）。"""
    with connect() as conn:
        if box_code:
            rows = conn.execute(
                "SELECT * FROM bypass_fingerprint WHERE box_code=? "
                "ORDER BY id DESC LIMIT ?",
                (box_code, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM bypass_fingerprint ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    return [_row(x) for x in rows]


def list_bypass_ledger(
    box_code: str | None = None, limit: int = 500
) -> list[dict[str, Any]]:
    """中转旁路账册：错区影子逐笔流水。"""
    with connect() as conn:
        if box_code:
            rows = conn.execute(
                "SELECT * FROM bypass_ledger WHERE box_code=? ORDER BY id DESC LIMIT ?",
                (box_code, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM bypass_ledger ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    return [_row(x) for x in rows]


def get_bypass_shadow(shadow_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute(
            "SELECT * FROM bypass_ledger WHERE id=?", (shadow_id,)
        ).fetchone()
    return _row(r) if r else None


def get_bypass_fingerprint(fingerprint: str) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute(
            "SELECT * FROM bypass_fingerprint WHERE fingerprint=?", (fingerprint,)
        ).fetchone()
    return _row(r) if r else None


def reconcile_shadows() -> dict[str, Any]:
    """同事务双写联查影子对账：账册逐笔数 vs 指纹集命中数必须平衡。"""
    with connect() as conn:
        groups = {
            r["fingerprint"]: dict(r)
            for r in conn.execute(
                "SELECT fingerprint, COUNT(*) AS ledger_count, "
                "MIN(created_at) AS first_at, MAX(created_at) AS last_at "
                "FROM bypass_ledger GROUP BY fingerprint"
            ).fetchall()
        }
        fps = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM bypass_fingerprint ORDER BY id"
            ).fetchall()
        ]
    rows: list[dict[str, Any]] = []
    balanced = True
    for fp in fps:
        ledger_count = int(groups.get(fp["fingerprint"], {}).get("ledger_count", 0))
        hit_count = int(fp["hit_count"])
        ok = ledger_count == hit_count and ledger_count > 0
        balanced = balanced and ok
        rows.append(
            {
                "fingerprint": fp["fingerprint"],
                "box_code": fp["box_code"],
                "lane_code": fp["lane_code"],
                "box_zone_code": fp["box_zone_code"],
                "lane_zone_code": fp["lane_zone_code"],
                "ledger_count": ledger_count,
                "fingerprint_hit_count": hit_count,
                "balanced": ok,
                "reason": fp["reason"],
                "last_seen_at": fp["last_seen_at"],
            }
        )
    fp_set = {fp["fingerprint"] for fp in fps}
    orphan_fingerprints = sorted(set(groups) - fp_set)
    balanced = balanced and not orphan_fingerprints
    return {
        "balanced": balanced,
        "rows": rows,
        "orphan_fingerprints": orphan_fingerprints,
        "ledger_total": sum(r["ledger_count"] for r in rows)
        + sum(int(groups[f].get("ledger_count", 0)) for f in orphan_fingerprints),
        "fingerprint_total": len(fps),
        "note": "旁路账册与指纹集为同事务双写两轨；联查计数一致才算对账平衡。",
    }


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM intake_lot ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(x) for x in cur.fetchall()]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM intake_lot WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '影收')
    if data.get("lot_no") in (None, ""):
        raise ValueError("lot_no不能为空")
    if data.get("box_code") in (None, ""):
        raise ValueError("box_code不能为空")
    if data.get("lane_code") in (None, ""):
        raise ValueError("lane_code不能为空")
    if data.get("product_sku") in (None, ""):
        raise ValueError("product_sku不能为空")
    if data.get("qty") in (None, ""):
        raise ValueError("qty不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    data["qty"] = int(data["qty"])
    data["actor"] = actor
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    # 正式收货必须过精确温区码核对口；影收等其它写入保留原台账直写。
    if str(data.get("status") or "") == "正式收货":
        return receive_formal(data, actor)
    return _insert_intake_row(data, actor)


INTAKE_COLUMNS = [
    "lot_no",
    "box_code",
    "lane_code",
    "product_sku",
    "qty",
    "status",
    "zone_code",
    "actor",
    "created_at",
    "updated_at",
]


def _insert_intake_row(data: dict[str, Any], actor: str) -> dict[str, Any]:
    values = [data.get(c) for c in INTAKE_COLUMNS]
    placeholders = ",".join("?" for _ in INTAKE_COLUMNS)
    with connect() as conn:
        cur = conn.execute(
            f"INSERT INTO intake_lot ({','.join(INTAKE_COLUMNS)}) "
            f"VALUES ({placeholders})",
            values,
        )
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("intake_lot", item_id, "create", "到件收货写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("intake_lot", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute("UPDATE intake_lot SET status=?, updated_at=? WHERE id=?", (status, now_iso(), item_id))
        conn.commit()
    audit("intake_lot", item_id, "status", transition_note("intake_lot", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def search_keyword(kw: str) -> list[dict[str, Any]]:
    kw = (kw or "").strip()
    rows = list_items(500)
    if not kw:
        return rows
    return [r for r in rows if kw in "|".join(str(v) for v in r.values())]


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by_status: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by_status[st] = by_status.get(st, 0) + 1
    return {"title": "到件收货", "total": len(rows), "by_status": by_status}


def assert_business_note() -> str:
    return "到件收货写口归属本服务；跨表联检须显式调用邻服务，禁止单点冒充齐套。"


def cross_check_notes(box_code: str) -> dict[str, Any]:
    with connect() as conn:
        binds = conn.execute("SELECT logger_no, status FROM logger_bind WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        exc = conn.execute("SELECT peak_c, status FROM excursion WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        holds = conn.execute("SELECT reason, status FROM hold_box WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        seals = conn.execute("SELECT seal_no, status FROM route_seal WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        certs = conn.execute("SELECT cert_no, status FROM release_cert WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
    return {
        "box_code": box_code,
        "loggers": [dict(r) for r in binds],
        "excursions": [dict(r) for r in exc],
        "holds": [dict(r) for r in holds],
        "seals": [dict(r) for r in seals],
        "certs": [dict(r) for r in certs],
        "note": assert_business_note(),
    }


def list_open_risks() -> list[str]:
    risks: list[str] = []
    for row in list_items(300):
        st = str(row.get("status") or "")
        if st in ("停用", "未关", "扣留中", "断封", "影收", "草案", "未齐", "待贯验"):
            risks.append(f"{row.get('id')}:{st}")
    return risks[:50]


def describe_for_page() -> dict[str, Any]:
    return {
        "service": "intake_svc.py",
        "title": "到件收货",
        "table": "intake_lot",
        "summary": summarize(),
        "risks": list_open_risks(),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查1: total={s['total']} status={s['by_status']}"

def checklist_item_02() -> str:
    """值班检查项 2：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查2: total={s['total']} status={s['by_status']}"

def checklist_item_03() -> str:
    """值班检查项 3：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查3: total={s['total']} status={s['by_status']}"

def checklist_item_04() -> str:
    """值班检查项 4：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查4: total={s['total']} status={s['by_status']}"

def checklist_item_05() -> str:
    """值班检查项 5：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查5: total={s['total']} status={s['by_status']}"

def checklist_item_06() -> str:
    """值班检查项 6：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查6: total={s['total']} status={s['by_status']}"

def checklist_item_07() -> str:
    """值班检查项 7：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查7: total={s['total']} status={s['by_status']}"

def checklist_item_08() -> str:
    """值班检查项 8：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查8: total={s['total']} status={s['by_status']}"

def checklist_item_09() -> str:
    """值班检查项 9：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查9: total={s['total']} status={s['by_status']}"

def checklist_item_10() -> str:
    """值班检查项 10：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查10: total={s['total']} status={s['by_status']}"

def checklist_item_11() -> str:
    """值班检查项 11：到件收货台账与邻表对照。"""
    s = summarize()
    return f"到件收货检查11: total={s['total']} status={s['by_status']}"
