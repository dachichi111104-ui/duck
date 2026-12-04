"""
Unit tests for Offline-First Sync Architecture (SyncWorker, BaseRepository, APIClient, TokenManager).
"""
from __future__ import annotations

import json
import sys
import unittest
from unittest.mock import MagicMock, patch

import pytest
import requests

from app.database.connection import init_database, session_scope
from app.database.models import Barn, Flock
from app.repositories.base_repository import BaseRepository
from app.sync.api_client import APIClient, AuthRequiredError
from app.sync.token_manager import TokenManager
from app.sync.sync_service import SyncWorker


class TestSyncService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_database()

    def setUp(self):
        self.token_manager = TokenManager()

    def test_offline_record_creation_sets_pending(self):
        """1. Thêm bản ghi khi mất mạng -> sync_status=PENDING."""
        with session_scope() as session:
            repo = BaseRepository()
            repo.model = Barn
            barn = Barn(
                code="TEST_BARN_SYNC_01",
                name="Chuồng Thử Nghiệm Sync",
                capacity=500,
                current_count=0
            )
            repo.add(session, barn)
            session.flush()

            self.assertEqual(barn.sync_status, "PENDING")
            self.assertIsNotNone(barn.last_modified_at)
            self.assertIsNone(barn.remote_id)

    @patch("app.sync.api_client.APIClient.request")
    def test_sync_push_updates_to_synced(self, mock_request):
        """2. Có mạng lại -> tự đẩy lên server, cập nhật SYNCED và remote_id."""
        mock_resp = MagicMock()
        mock_resp.status_code = 201
        mock_resp.json.return_value = {"id": 999111, "code": "TEST_BARN_SYNC_02"}
        mock_request.return_value = mock_resp

        worker = SyncWorker(interval=10)
        worker.api_client.request = mock_request

        barn_id = None
        with session_scope() as session:
            repo = BaseRepository()
            repo.model = Barn
            barn = Barn(
                code="TEST_BARN_SYNC_02",
                name="Chuồng Sync Thành Công",
                capacity=300
            )
            repo.add(session, barn)
            session.flush()
            barn_id = barn.id

        worker.push_pending_records()

        with session_scope() as session:
            repo = BaseRepository()
            repo.model = Barn
            saved_barn = repo.get_by_id(session, barn_id)
            self.assertEqual(saved_barn.sync_status, "SYNCED")
            self.assertEqual(saved_barn.remote_id, 999111)

    @patch("app.sync.api_client.APIClient.request")
    def test_sync_conflict_marks_conflict_status(self, mock_request):
        """3. Giả lập xung đột (Conflict 409) -> đánh dấu CONFLICT, không tự ghi đè."""
        mock_resp = MagicMock()
        mock_resp.status_code = 409
        mock_request.return_value = mock_resp

        worker = SyncWorker(interval=10)
        worker.api_client.request = mock_request

        barn_id = None
        with session_scope() as session:
            repo = BaseRepository()
            repo.model = Barn
            barn = Barn(
                code="TEST_BARN_CONFLICT_03",
                name="Chuồng Xung Đột",
                capacity=300,
                remote_id=888222
            )
            repo.add(session, barn)
            session.flush()
            barn_id = barn.id

        worker.push_pending_records()

        with session_scope() as session:
            repo = BaseRepository()
            repo.model = Barn
            saved_barn = repo.get_by_id(session, barn_id)
            self.assertEqual(saved_barn.sync_status, "CONFLICT")

    @patch("app.sync.api_client.requests.post")
    def test_token_expiration_and_refresh(self, mock_post):
        """4. Token hết hạn -> tự gọi refresh token hoặc dừng sync đúng cách."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "access_token": "new_access_token_abc",
            "refresh_token": "new_refresh_token_xyz"
        }
        mock_post.return_value = mock_resp

        self.token_manager.save_tokens("old_access", "valid_refresh")

        client = APIClient()
        new_token = client.refresh_access_token()

        self.assertEqual(new_token, "new_access_token_abc")
        self.assertEqual(self.token_manager.get_access_token(), "new_access_token_abc")


def _server_response(status: int, body: dict | None = None) -> requests.Response:
    """requests.Response thật: bool() trả về False khi mã >= 400 (MagicMock thì không)."""
    resp = requests.Response()
    resp.status_code = status
    resp._content = json.dumps(body or {}).encode("utf-8")
    resp.encoding = "utf-8"
    return resp


def _worker_with(response: requests.Response) -> SyncWorker:
    worker = SyncWorker(interval=30)
    worker.api_client.request = MagicMock(return_value=response)
    return worker


def _new_barn(code: str, remote_id: int | None = None) -> int:
    with session_scope() as session:
        barn = Barn(code=code, name=code, capacity=100, remote_id=remote_id, sync_status="PENDING")
        session.add(barn)
        session.flush()
        return barn.id


def _status_of(barn_id: int) -> str:
    with session_scope() as session:
        return session.get(Barn, barn_id).sync_status


@pytest.mark.parametrize("response, expected", [
    (_server_response(400, {"detail": "Mã chuồng đã tồn tại"}), "SYNCED"),
    (_server_response(409, {"detail": "Barn already exists"}), "SYNCED"),
    (_server_response(409, {"detail": "Version mismatch"}), "CONFLICT"),
    (_server_response(400, {"detail": "Khu vực không tồn tại"}), "PENDING"),
    (_server_response(422, {"detail": "capacity: field required"}), "PENDING"),
    (_server_response(500), "PENDING"),
])
def test_rejected_create_with_real_response(response, expected):
    barn_id = _new_barn("REAL-NEW")
    _worker_with(response).push_pending_records()
    assert _status_of(barn_id) == expected


def test_conflict_on_update_with_real_response():
    barn_id = _new_barn("REAL-UPD", remote_id=4242)
    worker = _worker_with(_server_response(409, {"detail": "Conflict"}))
    raised = []
    worker.conflict_occurred.connect(lambda name, local_id: raised.append((name, local_id)))
    worker.push_pending_records()
    assert _status_of(barn_id) == "CONFLICT"
    assert raised == [("Barn", barn_id)]


def test_offline_backoff_doubles_and_resets():
    worker = SyncWorker(interval=30)
    worker.api_client.check_health = MagicMock(return_value={"online": False})
    delays = []
    for _ in range(7):
        worker._record_cycle(worker.perform_sync_cycle())
        delays.append(worker._backoff_delay)
    assert delays == [30, 60, 120, 240, 480, 600, 600]
    worker.wake()
    assert worker._backoff_delay == 30


@pytest.mark.parametrize("username, password, attempts", [
    ("staff", "staff123", ["staff123", "password123"]),
    ("someone", "my-own-secret", ["my-own-secret"]),
    ("admin", "changed-password", ["changed-password"]),
])
def test_web_demo_password_only_for_seed_accounts(username, password, attempts):
    worker = SyncWorker(interval=30)
    worker.api_client.token_manager.save_credentials(username, password)
    worker.api_client.login = MagicMock(side_effect=ValueError("rejected"))
    assert worker._ensure_authenticated(force_login=True) is False
    assert [c.args[1] for c in worker.api_client.login.call_args_list] == attempts


def test_saved_credentials_survive_token_renewal_and_expiry():
    """Token mới hoặc token hết hạn không được làm mất thông tin đăng nhập tự động."""
    tokens = TokenManager()
    tokens.save_credentials("manager", "Mật-khẩu bí mật")
    tokens.save_tokens("access-1", "refresh-1")
    assert tokens.get_credentials() == ("manager", "Mật-khẩu bí mật")
    tokens.clear_session()
    assert tokens.get_access_token() is None
    assert tokens.get_credentials() == ("manager", "Mật-khẩu bí mật")
    tokens.clear_tokens()
    assert tokens.get_credentials() == (None, None)


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI chỉ có trên Windows")
def test_saved_password_is_not_stored_as_plain_text():
    tokens = TokenManager()
    tokens.save_credentials("admin", "very-secret-value")
    assert "very-secret-value" not in tokens.file_path.read_text(encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
