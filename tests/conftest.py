"""
Shared test fixtures.

Each test run points the app at a fresh temp SQLite file so tests never
touch the real data/database/wild_duck_farm.db used by the desktop app.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

# Test không được chạm server thật: đặt TRƯỚC khi bất kỳ module `app` nào đọc cấu hình
os.environ["WDF_API_BASE_URL"] = "http://127.0.0.1:9/api/v1"
os.environ["WDF_SYNC_ENABLED"] = "false"

# Ensure `app` package is importable when running `pytest` from repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(autouse=True)
def isolated_database(monkeypatch, tmp_path):
    """Point the app at a throwaway SQLite DB for every test."""
    db_file = tmp_path / "test_wild_duck_farm.db"
    monkeypatch.setenv("WDF_DATABASE_URL", f"sqlite:///{db_file}")

    # Reset cached engine/session singletons so the new URL takes effect.
    import app.database.connection as connection
    connection._engine = None
    connection._SessionFactory = None
    monkeypatch.setattr(connection, "DATABASE_URL", f"sqlite:///{db_file}", raising=False)

    # Token đăng nhập, cài đặt, ảnh bằng chứng và log của người dùng không bị test ghi đè
    import app.sync.token_manager as token_manager
    import app.services.settings_service as settings_service
    import app.services.clip_service as clip_service
    monkeypatch.setattr(token_manager, "TOKEN_STORAGE_FILE", tmp_path / "tokens.json")
    monkeypatch.setattr(settings_service, "SETTINGS_FILE", tmp_path / "app_settings.json")
    monkeypatch.setattr(clip_service, "CLIPS_DIR", tmp_path / "clips")

    from app.database.connection import init_database
    init_database()
    yield
