#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""race_cs_11 · coldspan-11 樊冷箱14 温区错配 · 并发双请求验收脚本。

两席（独立登录会话）在屏障后同时：
  第一波：向到件收货口提交樊冷箱14 的错温区「正式收货」（不同批号、同一错廊道键）；
  第二波：向廊道占用锁写口抢占同一廊道键 + 同一箱。

随后按主链五页顺序联核：廊道名册温区灯 → 到件收货正式行/旁路指纹 →
超温事件不代关 → 放行证不出 → 交班贯验不双绿，并做影子对账。

用法：
  python race_cs_11.py                         # 连 http://127.0.0.1:13110，不通则本地自启
  python race_cs_11.py --base-url http://127.0.0.1:13110
  python race_cs_11.py --spawn                 # 强制在本机临时库启动 uvicorn 再跑
仅依赖 Python 标准库（自启服务需要后端依赖已安装）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parent
BACKEND = WORKSPACE / "backend"
FRONTEND = WORKSPACE / "frontend"

F11_BOX = "樊冷箱14"
WRONG_LANE = "L-F11-MIS"
WRONG_ZONE_CODE = "F11-ZC-CHL-04"
BOX_ZONE_CODE = "F11-ZC-FRZ-18"
CORRIDOR_KEY = f"{WRONG_LANE}@{WRONG_ZONE_CODE}"
USERNAME = os.environ.get("CS_USER", "dispatcher")
PASSWORD = os.environ.get("CS_PASS", "coldspan")

PAGE_CHECKS = [
    ("/lanes", "廊道名册", "廊道名册"),
    ("/intake", "到件收货", "到件收货"),
    ("/excursions", "超温事件", "超温事件"),
    ("/releases", "放行证", "放行证"),
    ("/surveys", "交班贯验", "交班贯验"),
]


class SeatClient:
    """一个席位：独立 Cookie 会话 + 标准库 HTTP。"""

    def __init__(self, base_url: str, seat: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.seat = seat
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        url = self.base_url + path
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", "replace")
                status = resp.status
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            status = e.code
        try:
            return status, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return status, {"_raw": raw[:500]}

    def login(self) -> bool:
        st, data = self.request(
            "POST", "/api/login", {"username": USERNAME, "password": PASSWORD}
        )
        # Litestar 对 POST 默认返回 201；只要 2xx 且 ok 即登录成功（Cookie 已落 jar）。
        return 200 <= st < 300 and bool(data.get("ok"))


class Report:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        with self.lock:
            self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name}" + (f" — {detail}" if detail else ""))
        return bool(ok)

    @property
    def ok_all(self) -> bool:
        return all(c["ok"] for c in self.checks)


def wait_for_login_page(base_url: str, timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base_url + "/login", timeout=3) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.5)
    return False


def spawn_server() -> tuple[subprocess.Popen, str, Path]:
    """在临时数据目录上自启 uvicorn，返回 (进程, base_url, 数据目录)。"""
    data_dir = Path(tempfile.mkdtemp(prefix="race-cs11-data-"))
    port = _free_port()
    env = dict(os.environ)
    env.update(
        {
            "COLDSPAN_DATA": str(data_dir),
            "COLDSPAN_FRONTEND": str(FRONTEND),
            "PYTHONPATH": str(BACKEND) + os.pathsep + env.get("PYTHONPATH", ""),
            "COLDSPAN_SECRET": "race-cs11-dev-secret",
        }
    )
    log = open(data_dir / "uvicorn.log", "wb")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--app-dir",
            str(BACKEND),
        ],
        cwd=str(BACKEND),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    if not wait_for_login_page(base):
        log.flush()
        raise RuntimeError(f"自启服务失败，见 {data_dir / 'uvicorn.log'}")
    return proc, base, data_dir


def _free_port() -> int:
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def run(base_url: str, report: Report) -> int:
    print(f"== race_cs_11 · target {base_url} ==")
    seat_a = SeatClient(base_url, "席甲")
    seat_b = SeatClient(base_url, "席乙")
    report.check("两席登录（dispatcher 写权限）", seat_a.login() and seat_b.login())

    # ---------- 第一波：两席并发提交错温区正式收货 ----------
    barrier = threading.Barrier(2)
    intake_out: dict[str, tuple[int, Any]] = {}

    def intake_race(client: SeatClient, seat: str, lot: str) -> None:
        barrier.wait(timeout=15)
        body = {
            "lot_no": lot,
            "box_code": F11_BOX,
            "lane_code": WRONG_LANE,
            "product_sku": "SKU-FAN14",
            "qty": 14,
            "status": "正式收货",
            "zone_code": BOX_ZONE_CODE,
            "seat": seat,
        }
        intake_out[seat] = client.request("POST", "/api/intake", body)

    t1 = threading.Thread(
        target=intake_race, args=(seat_a, "席甲", "LOT-RACE-11-A"), name="race-intake-a"
    )
    t2 = threading.Thread(
        target=intake_race, args=(seat_b, "席乙", "LOT-RACE-11-B"), name="race-intake-b"
    )
    t1.start(); t2.start(); t1.join(30); t2.join(30)

    for seat in ("席甲", "席乙"):
        st, data = intake_out.get(seat, (0, {}))
        detail = str(data.get("detail") or data.get("message") or data)
        report.check(
            f"收货口拒绝 {seat} 错温区正式写入（400 + 精确码拒因）",
            st == 400 and "温区码错配" in detail and BOX_ZONE_CODE in detail
            and WRONG_ZONE_CODE in detail,
            f"status={st} detail={detail[:160]}",
        )

    # ---------- 收货列表：无樊冷箱14 正式行 ----------
    st, data = seat_a.request("GET", "/api/intake?limit=500")
    items = data.get("items", []) if isinstance(data, dict) else []
    f11_formal = [
        r for r in items
        if r.get("box_code") == F11_BOX and r.get("status") == "正式收货"
    ]
    report.check(
        "收货列表无樊冷箱14 错温区正式行（正式行不变多）",
        st == 200 and len(f11_formal) == 0,
        f"正式行数={len(f11_formal)}",
    )

    # ---------- 旁路指纹集：同一错区条折叠，命中 2 次 ----------
    st, fp_data = seat_a.request(
        "GET", "/api/intake/bypass/fingerprints?box=" + urllib.parse.quote(F11_BOX)
    )
    fps = fp_data.get("items", []) if isinstance(fp_data, dict) else []
    report.check(
        "收货屏改读旁路指纹集：樊冷箱14 恰一条错区条",
        st == 200 and len(fps) == 1,
        f"指纹条数={len(fps)}",
    )
    if fps:
        fp = fps[0]
        report.check(
            "指纹集携带两边精确码且两席命中计数=2",
            fp.get("box_zone_code") == BOX_ZONE_CODE
            and fp.get("lane_zone_code") == WRONG_ZONE_CODE
            and int(fp.get("hit_count", 0)) == 2
            and "错配" in str(fp.get("reason", "")),
            f"fp={fp.get('fingerprint')} hit={fp.get('hit_count')}",
        )

    st, led_data = seat_a.request(
        "GET", "/api/intake/bypass/ledger?box=" + urllib.parse.quote(F11_BOX)
    )
    shadows = led_data.get("items", []) if isinstance(led_data, dict) else []
    report.check(
        "中转旁路账册逐笔留下两席影子（同事务双写轨一）",
        st == 200 and len(shadows) == 2
        and all("温区码错配" in str(s.get("reason", "")) for s in shadows),
        f"影子笔数={len(shadows)}",
    )

    st, recon = seat_a.request("GET", "/api/intake/bypass/reconcile")
    row = next(
        (r for r in recon.get("rows", []) if r.get("fingerprint") == (fps[0].get("fingerprint") if fps else None)),
        None,
    )
    report.check(
        "同事务双写联查影子对账平衡（账册2=指纹命中2）",
        st == 200 and bool(recon.get("balanced")) and row is not None
        and row["ledger_count"] == 2 and row["fingerprint_hit_count"] == 2,
        json.dumps(row, ensure_ascii=False) if row else str(recon)[:200],
    )

    # ---------- 第二波：两席并发抢占同一廊道键占用锁 ----------
    barrier2 = threading.Barrier(2)
    occ_out: dict[str, tuple[int, Any]] = {}

    def occ_race(client: SeatClient, seat: str) -> None:
        barrier2.wait(timeout=15)
        body = {
            "occ_key": CORRIDOR_KEY,
            "lane_code": WRONG_LANE,
            "zone_code": WRONG_ZONE_CODE,
            "box_code": F11_BOX,
            "fingerprint": "F11FP-RACE-CS11",
            "seat": seat,
        }
        occ_out[seat] = client.request("POST", "/api/corridor/occupations", body)

    t3 = threading.Thread(target=occ_race, args=(seat_a, "席甲"), name="race-occ-a")
    t4 = threading.Thread(target=occ_race, args=(seat_b, "席乙"), name="race-occ-b")
    t3.start(); t4.start(); t3.join(30); t4.join(30)

    occ_status = {seat: occ_out.get(seat, (0, {}))[0] for seat in ("席甲", "席乙")}
    success_seats = [s for s, stt in occ_status.items() if stt in (200, 201)]
    conflict_seats = [s for s, stt in occ_status.items() if stt == 409]
    conflict_detail = ""
    for s in conflict_seats:
        conflict_detail = str(occ_out[s][1].get("detail") or "")
    report.check(
        "同一廊道键并发占用：恰好一席成功、一席 409 冲突",
        len(success_seats) == 1 and len(conflict_seats) == 1,
        f"status={occ_status} conflict={conflict_detail[:120]}",
    )
    if conflict_seats:
        report.check(
            "占用冲突拒因明示同一廊道不收第二笔",
            "同一廊道" in conflict_detail and "占用" in conflict_detail,
            conflict_detail[:160],
        )

    st, occ_data = seat_a.request(
        "GET", "/api/corridor/occupations?occ_key=" + urllib.parse.quote(CORRIDOR_KEY)
    )
    occs = occ_data.get("items", []) if isinstance(occ_data, dict) else []
    active = [o for o in occs if o.get("status") == "占用中"]
    report.check(
        "廊道占用名册同一廊道键仅一笔活跃占用",
        st == 200 and len(active) == 1 and active[0].get("box_code") == F11_BOX,
        f"活跃占用={len(active)} total={len(occs)}",
    )

    # ---------- 五页依次核（页面可开 + 下游读口不双绿） ----------
    for path, title, keyword in PAGE_CHECKS:
        try:
            with seat_a.opener.open(base_url + path, timeout=15) as resp:
                html = resp.read().decode("utf-8", "replace")
                ok = resp.status == 200 and keyword in html
                report.check(f"五页核验 {title}（{path}）", ok, f"http={resp.status}")
        except Exception as e:  # noqa: BLE001
            report.check(f"五页核验 {title}（{path}）", False, repr(e))

    st, lanes_data = seat_a.request("GET", "/api/lanes?limit=500")
    lane_row = next(
        (x for x in lanes_data.get("items", []) if x.get("lane_code") == WRONG_LANE),
        None,
    )
    light_st, light_data = seat_a.request(
        "GET", "/api/lanes/zone-light?box=" + urllib.parse.quote(F11_BOX)
    )
    light = light_data.get("light", {}) if isinstance(light_data, dict) else {}
    report.check(
        "廊道名册温区灯不再假匹配（精确码读正式集合）",
        light_st == 200 and light.get("match") is False and light.get("light") != "匹配"
        and lane_row is not None and lane_row.get("zone_code") == WRONG_ZONE_CODE,
        f"light={light.get('light')} reason={str(light.get('reason'))[:120]}",
    )

    st, exc_data = seat_a.request("GET", "/api/excursions?limit=500")
    f11_exc = [
        r for r in exc_data.get("items", []) if r.get("box_code") == F11_BOX
    ]
    report.check(
        "超温事件页：樊冷箱14 无事件，脚本未代关任何超温",
        st == 200 and len(f11_exc) == 0,
        f"樊冷箱14 超温事件数={len(f11_exc)}",
    )

    st, rel_data = seat_a.request("GET", "/api/releases?limit=500")
    f11_certs = [
        r for r in rel_data.get("items", [])
        if r.get("box_code") == F11_BOX and r.get("status") == "正式"
    ]
    report.check(
        "放行证页：樊冷箱14 不出正式放行证",
        st == 200 and len(f11_certs) == 0,
        f"正式放行证数={len(f11_certs)}",
    )

    st, sv_data = seat_a.request("GET", "/api/surveys?limit=500")
    f11_surveys = [
        r for r in sv_data.get("items", []) if r.get("box_code") == F11_BOX
    ]
    st, ev = seat_a.request(
        "POST", "/api/linkage/evaluate", {"box_code": F11_BOX}
    )
    handoff_ready = bool(ev.get("handoff", {}).get("ready")) if isinstance(ev, dict) else False
    report.check(
        "交班贯验页：樊冷箱14 无贯验单且联检不双绿",
        200 <= st < 300 and len(f11_surveys) == 0 and handoff_ready is False,
        f"evaluate_http={st} 贯验单={len(f11_surveys)} handoff_ready={handoff_ready}",
    )

    return 0 if report.ok_all else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="coldspan-11 并发双请求验收 race_cs_11")
    parser.add_argument("--base-url", default=os.environ.get("CS_BASE_URL", "http://127.0.0.1:13110"))
    parser.add_argument("--spawn", action="store_true", help="强制本地临时库自启服务")
    parser.add_argument("--keep-data", action="store_true", help="自启模式保留临时数据目录")
    args = parser.parse_args(argv)

    report = Report()
    proc: subprocess.Popen | None = None
    data_dir: Path | None = None
    base_url = args.base_url

    try:
        if args.spawn:
            proc, base_url, data_dir = spawn_server()
        elif not wait_for_login_page(base_url, timeout=3):
            print(f"[info] {base_url} 不可达，改为本地临时库自启 uvicorn …")
            proc, base_url, data_dir = spawn_server()
        code = run(base_url, report)
    except Exception as e:  # noqa: BLE001
        print(f"[FATAL] race_cs_11 运行异常: {type(e).__name__}: {e}")
        code = 2
    finally:
        report_path = Path(tempfile.gettempdir()) / "race_cs_11_report.json"
        report_path.write_text(
            json.dumps(report.checks, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n报告已写入 {report_path}")
        print(f"汇总：{sum(1 for c in report.checks if c['ok'])}/{len(report.checks)} 项通过")
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            if data_dir and not args.keep_data:
                shutil.rmtree(data_dir, ignore_errors=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
