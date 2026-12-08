from __future__ import annotations

import pytest

from app import db
from app.config import get_settings


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    """每个测试用独立的 SQLite 与数据目录，互不污染真实数据。"""
    monkeypatch.setenv("SCC_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SCC_PROFILE_DIR", str(tmp_path / "profiles"))
    get_settings.cache_clear()
    db.close_db()
    db.init_db()
    try:
        yield tmp_path
    finally:
        db.close_db()
        get_settings.cache_clear()
