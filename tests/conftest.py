# -*- coding: utf-8 -*-
"""coldspan-11 / test_cs_f11 系列共享夹具。

每个用例拿到独立临时 SQLite：以会话级已建表模板文件复制到 tmp_path，
再改写 db 模块的 DATA_DIR/DB_PATH（db.DB_PATH 在导入期定型，
monkeypatch 环境变量对已导入模块无效）。复制模板避免每个用例重跑
全量 DDL（本环境首次建库 fsync 较慢）。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

# 供未使用 cs_db 的收集/导入阶段兜底；cs_db 会按用例切到 tmp_path。
os.environ.setdefault("COLDSPAN_DATA", tempfile.mkdtemp(prefix="coldspan-pytest-"))

import pytest  # noqa: E402

import db  # noqa: E402

# 会话级建表模板（只建结构，不带数据）。
_TEMPLATE_DIR = Path(tempfile.mkdtemp(prefix="cs-template-"))
_TEMPLATE_DB = _TEMPLATE_DIR / "template.sqlite3"
_ORIG_DATA_DIR, _ORIG_DB_PATH = db.DATA_DIR, db.DB_PATH
db.DATA_DIR = _TEMPLATE_DIR
db.DB_PATH = _TEMPLATE_DB
db.ensure_db()
db.DATA_DIR = _ORIG_DATA_DIR
db.DB_PATH = _ORIG_DB_PATH


@pytest.fixture
def cs_db(tmp_path, monkeypatch):
    data_dir = tmp_path / "csdata"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "coldspan.sqlite3"
    shutil.copyfile(_TEMPLATE_DB, db_path)
    monkeypatch.setattr(db, "DATA_DIR", data_dir)
    monkeypatch.setattr(db, "DB_PATH", db_path)
    # 富夹具：两条带精确温区码的廊道 + 樊冷箱14 冷链快照（幂等 upsert）。
    from f11_case import seed_f11_scene

    seed_f11_scene()
    return data_dir
