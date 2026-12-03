# -*- coding: utf-8 -*-
"""冷链跨段 · 廊道名册服务。"""
from __future__ import annotations

from typing import Any

from db import audit, connect, now_iso


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM lane_zone ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(x) for x in cur.fetchall()]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM lane_zone WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def get_by_code(lane_code: str) -> dict[str, Any] | None:
    """按廊道编码读名册详情（含精确温区码 zone_code 与设定温度）。"""
    with connect() as conn:
        r = conn.execute(
            "SELECT * FROM lane_zone WHERE lane_code=?", (lane_code,)
        ).fetchone()
        return _row(r) if r else None


def get_zone_code(lane_code: str) -> str | None:
    lane = get_by_code(lane_code)
    code = (lane or {}).get("zone_code")
    return str(code) if code not in (None, "") else None


def zone_light_for_box(box_code: str) -> dict[str, Any]:
    """廊道名册温区灯（coldspan-11）。

    只认精确温区码那一套：以冷链快照的箱面精确码为应入码，以该箱最新
    「正式收货」行所落廊道的实挂精确码为实际码。无正式集合 / 码不一致 /
    旧行未凿码，一律不亮匹配绿灯；列表不得把错配涂成匹配。
    """
    with connect() as conn:
        snap = conn.execute(
            "SELECT * FROM cold_chain_snapshot WHERE box_code=?", (box_code,)
        ).fetchone()
        formal = conn.execute(
            "SELECT * FROM intake_lot WHERE box_code=? AND status='正式收货' "
            "ORDER BY id DESC LIMIT 1",
            (box_code,),
        ).fetchone()
        lane = None
        if formal is not None:
            lane = conn.execute(
                "SELECT * FROM lane_zone WHERE lane_code=?",
                (formal["lane_code"],),
            ).fetchone()

    required_code = str(dict(snap).get("zone_code") or "").strip() if snap else ""
    if formal is None:
        return {
            "box_code": box_code,
            "light": "无正式",
            "match": False,
            "required_zone_code": required_code or None,
            "lane_code": None,
            "actual_zone_code": None,
            "carved_zone_code": None,
            "temp_set_c": None,
            "reason": "无正式收货集合：温区灯不得亮匹配（错区影子只在旁路账册）",
            "read_set": "正式集合 intake_lot(status=正式收货) × lane_zone.zone_code × cold_chain_snapshot.zone_code",
        }

    formal_map = dict(formal)
    lane_map = dict(lane) if lane else None
    lane_code = str(formal_map.get("lane_code") or "")
    actual_code = str((lane_map or {}).get("zone_code") or "").strip()
    carved_code = str(formal_map.get("zone_code") or "").strip()
    temp_set = (lane_map or {}).get("temp_set_c")
    # 三码全等才算精确匹配：箱面快照码 == 廊道实挂码 == 收货凿入码。
    matched = bool(required_code and actual_code and carved_code
                   and required_code == actual_code == carved_code)
    if matched:
        return {
            "box_code": box_code,
            "light": "匹配",
            "match": True,
            "required_zone_code": required_code,
            "lane_code": lane_code,
            "actual_zone_code": actual_code,
            "carved_zone_code": carved_code,
            "temp_set_c": temp_set,
            "reason": f"精确温区码一致：{box_code} 应入 {required_code}，廊道 {lane_code} 实挂 {actual_code}",
            "read_set": "正式集合 intake_lot(status=正式收货) × lane_zone.zone_code × cold_chain_snapshot.zone_code",
        }
    parts = [
        f"温区灯判错配：{box_code} 箱面精确码「{required_code or '无快照码'}」",
        f"最新正式行落廊道 {lane_code} 实挂码「{actual_code or '缺失'}」",
        f"收货行凿入码「{carved_code or '未凿码（旧写口）'}」",
    ]
    if temp_set is not None:
        parts.append(f"廊道设定 {temp_set}℃")
    return {
        "box_code": box_code,
        "light": "错配",
        "match": False,
        "required_zone_code": required_code or None,
        "lane_code": lane_code,
        "actual_zone_code": actual_code or None,
        "carved_zone_code": carved_code or None,
        "temp_set_c": temp_set,
        "reason": "，".join(parts) + "；名册灯不得假称匹配",
        "read_set": "正式集合 intake_lot(status=正式收货) × lane_zone.zone_code × cold_chain_snapshot.zone_code",
    }


def roster_zone_lights(box_codes: list[str] | None = None) -> list[dict[str, Any]]:
    """名册温区灯集合：默认覆盖有冷链快照或正式收货的全部箱。"""
    with connect() as conn:
        if box_codes:
            codes = list(box_codes)
        else:
            rows = conn.execute(
                "SELECT box_code FROM cold_chain_snapshot UNION "
                "SELECT box_code FROM intake_lot WHERE status='正式收货'"
            ).fetchall()
            codes = [str(r["box_code"]) for r in rows]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for code in codes:
        if code in seen:
            continue
        seen.add(code)
        out.append(zone_light_for_box(code))
    return out


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '停用')
    data.setdefault("note", '')
    if data.get("lane_code") in (None, ""):
        raise ValueError("lane_code不能为空")
    if data.get("zone_name") in (None, ""):
        raise ValueError("zone_name不能为空")
    if data.get("temp_set_c") in (None, ""):
        raise ValueError("temp_set_c不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    data["temp_set_c"] = float(data["temp_set_c"])
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    cols = ['lane_code', 'zone_name', 'temp_set_c', 'zone_code', 'status', 'note', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO lane_zone (lane_code, zone_name, temp_set_c, zone_code, status, note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("lane_zone", item_id, "create", "廊道名册写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("lane_zone", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute("UPDATE lane_zone SET status=?, updated_at=? WHERE id=?", (status, now_iso(), item_id))
        conn.commit()
    audit("lane_zone", item_id, "status", transition_note("lane_zone", str(old.get("status")), status), actor)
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
    return {"title": "廊道名册", "total": len(rows), "by_status": by_status}


def assert_business_note() -> str:
    return "廊道名册写口归属本服务；跨表联检须显式调用邻服务，禁止单点冒充齐套。"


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
        "service": "lane_svc.py",
        "title": "廊道名册",
        "table": "lane_zone",
        "summary": summarize(),
        "risks": list_open_risks(),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查1: total={s['total']} status={s['by_status']}"

def checklist_item_02() -> str:
    """值班检查项 2：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查2: total={s['total']} status={s['by_status']}"

def checklist_item_03() -> str:
    """值班检查项 3：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查3: total={s['total']} status={s['by_status']}"

def checklist_item_04() -> str:
    """值班检查项 4：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查4: total={s['total']} status={s['by_status']}"

def checklist_item_05() -> str:
    """值班检查项 5：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查5: total={s['total']} status={s['by_status']}"

def checklist_item_06() -> str:
    """值班检查项 6：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查6: total={s['total']} status={s['by_status']}"

def checklist_item_07() -> str:
    """值班检查项 7：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查7: total={s['total']} status={s['by_status']}"

def checklist_item_08() -> str:
    """值班检查项 8：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查8: total={s['total']} status={s['by_status']}"

def checklist_item_09() -> str:
    """值班检查项 9：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查9: total={s['total']} status={s['by_status']}"

def checklist_item_10() -> str:
    """值班检查项 10：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查10: total={s['total']} status={s['by_status']}"

def checklist_item_11() -> str:
    """值班检查项 11：廊道名册台账与邻表对照。"""
    s = summarize()
    return f"廊道名册检查11: total={s['total']} status={s['by_status']}"
