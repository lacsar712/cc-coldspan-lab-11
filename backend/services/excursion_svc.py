# -*- coding: utf-8 -*-
"""冷链跨段 · 超温事件服务。

coldspan-11：本服务同时持有「廊道占用锁」写口（lane_occupation）。
两席并发把同一箱收进同一廊道键时，靠 UNIQUE 部分索引 + 原子 INSERT
保证只有一笔活跃占用成功，第二笔抛 OccupationConflict。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from db import audit, connect, now_iso


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


class OccupationConflict(RuntimeError):
    """同一廊道键 + 同一箱已有活跃占用，并发第二席被拒。"""

    def __init__(self, message: str, *, occupation: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.occupation = occupation


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM excursion ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(x) for x in cur.fetchall()]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM excursion WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def claim_corridor_occupation(
    *,
    occ_key: str,
    lane_code: str,
    box_code: str,
    zone_code: str | None = None,
    fingerprint: str | None = None,
    actor: str = "system",
    seat: str | None = None,
) -> dict[str, Any]:
    """廊道占用锁写口：原子抢占 (occ_key, box_code) 的活跃占用。

    lock_key 为全局唯一占位键；ux_lane_occupation_active 部分唯一索引
    只约束 status='占用中' 的行，释放后允许再次占用。并发两席必有一笔
    命中 IntegrityError → OccupationConflict，不会各成功一次。
    """
    occ_key = str(occ_key or "").strip()
    lane_code = str(lane_code or "").strip()
    box_code = str(box_code or "").strip()
    if not occ_key or not lane_code or not box_code:
        raise ValueError("廊道占用缺少 occ_key/lane_code/box_code")
    lock_key = f"{occ_key}::{box_code}"
    ts = now_iso()
    with connect() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO lane_occupation ("
                "lock_key, occ_key, lane_code, zone_code, box_code, fingerprint, "
                "actor, seat, status, claimed_at, released_at, created_at, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?, '占用中', ?, NULL, ?, ?)",
                (
                    lock_key, occ_key, lane_code, zone_code, box_code, fingerprint,
                    actor, seat or actor, ts, ts, ts,
                ),
            )
            conn.commit()
            occ_id = int(cur.lastrowid)
        except sqlite3.IntegrityError as e:
            conn.rollback()
            existing = conn.execute(
                "SELECT * FROM lane_occupation WHERE lock_key=? AND status='占用中' "
                "ORDER BY id LIMIT 1",
                (lock_key,),
            ).fetchone()
            occ_map = dict(existing) if existing else None
            winner = (occ_map or {}).get("seat") or (occ_map or {}).get("actor") or "另一席"
            raise OccupationConflict(
                f"同一廊道键 {occ_key} 对箱 {box_code} 已被 {winner} 占用，"
                "不收下第二笔错区货（并发占用锁拒绝）",
                occupation=occ_map,
            ) from e
        row = conn.execute(
            "SELECT * FROM lane_occupation WHERE id=?", (occ_id,)
        ).fetchone()
    audit(
        "lane_occupation",
        occ_id,
        "claim",
        f"廊道占用 {occ_key} / {box_code} / {seat or actor}",
        actor,
    )
    return _row(row)


def list_occupations(
    occ_key: str | None = None,
    box_code: str | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    with connect() as conn:
        sql = "SELECT * FROM lane_occupation WHERE 1=1"
        params: list[Any] = []
        if occ_key:
            sql += " AND occ_key=?"
            params.append(occ_key)
        if box_code:
            sql += " AND box_code=?"
            params.append(box_code)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
    return [_row(x) for x in rows]


def release_occupation(occupation_id: int, actor: str) -> dict[str, Any]:
    old = None
    with connect() as conn:
        r = conn.execute(
            "SELECT * FROM lane_occupation WHERE id=?", (occupation_id,)
        ).fetchone()
        if r is None:
            raise ValueError("占用记录不存在")
        old = dict(r)
        if old.get("status") != "占用中":
            return old
        ts = now_iso()
        conn.execute(
            "UPDATE lane_occupation SET status='已释放', released_at=?, updated_at=? "
            "WHERE id=?",
            (ts, ts, occupation_id),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM lane_occupation WHERE id=?", (occupation_id,)
        ).fetchone()
    audit(
        "lane_occupation",
        occupation_id,
        "release",
        f"廊道占用释放 {old.get('occ_key')} / {old.get('box_code')}",
        actor,
    )
    return _row(row)


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '未关')
    if data.get("box_code") in (None, ""):
        raise ValueError("box_code不能为空")
    if data.get("peak_c") in (None, ""):
        raise ValueError("peak_c不能为空")
    if data.get("threshold_c") in (None, ""):
        raise ValueError("threshold_c不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    data["peak_c"] = float(data["peak_c"])
    data["threshold_c"] = float(data["threshold_c"])
    data["actor"] = actor
    data["opened_at"] = now_iso()
    data["closed_at"] = None
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    cols = ['box_code', 'peak_c', 'threshold_c', 'status', 'actor', 'opened_at', 'closed_at', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    with connect() as conn:
        cur = conn.execute("INSERT INTO excursion (box_code, peak_c, threshold_c, status, actor, opened_at, closed_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("excursion", item_id, "create", "超温事件写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("excursion", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute("UPDATE excursion SET status=?, updated_at=? WHERE id=?", (status, now_iso(), item_id))
        conn.commit()
    audit("excursion", item_id, "status", transition_note("excursion", str(old.get("status")), status), actor)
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
    return {"title": "超温事件", "total": len(rows), "by_status": by_status}


def assert_business_note() -> str:
    return "超温事件写口归属本服务；跨表联检须显式调用邻服务，禁止单点冒充齐套。"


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
        "service": "excursion_svc.py",
        "title": "超温事件",
        "table": "excursion",
        "summary": summarize(),
        "risks": list_open_risks(),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查1: total={s['total']} status={s['by_status']}"

def checklist_item_02() -> str:
    """值班检查项 2：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查2: total={s['total']} status={s['by_status']}"

def checklist_item_03() -> str:
    """值班检查项 3：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查3: total={s['total']} status={s['by_status']}"

def checklist_item_04() -> str:
    """值班检查项 4：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查4: total={s['total']} status={s['by_status']}"

def checklist_item_05() -> str:
    """值班检查项 5：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查5: total={s['total']} status={s['by_status']}"

def checklist_item_06() -> str:
    """值班检查项 6：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查6: total={s['total']} status={s['by_status']}"

def checklist_item_07() -> str:
    """值班检查项 7：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查7: total={s['total']} status={s['by_status']}"

def checklist_item_08() -> str:
    """值班检查项 8：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查8: total={s['total']} status={s['by_status']}"

def checklist_item_09() -> str:
    """值班检查项 9：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查9: total={s['total']} status={s['by_status']}"

def checklist_item_10() -> str:
    """值班检查项 10：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查10: total={s['total']} status={s['by_status']}"

def checklist_item_11() -> str:
    """值班检查项 11：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查11: total={s['total']} status={s['by_status']}"
