"""
Token Manager for desktop app authentication storage.

Persists JWT access_token, refresh_token, and user session profile
locally in data/tokens.json so that offline logins work seamlessly.
The password kept for automatic re-login is encrypted with Windows DPAPI
(readable only by the same Windows account).
"""
from __future__ import annotations

import base64
import ctypes
import json
import logging
import sys
import datetime as dt
from typing import Any

from app.config.settings import TOKEN_STORAGE_FILE

logger = logging.getLogger("wdf.sync.tokens")

_CREDENTIAL_KEYS = ("username", "password", "password_dpapi")


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Mã hóa/giải mã bằng DPAPI của Windows (gắn với tài khoản Windows hiện tại)."""
    buffer = ctypes.create_string_buffer(data, len(data))
    source = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    result = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    func = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ui_forbidden = 0x1
    if not func(ctypes.byref(source), None, None, None, None, ui_forbidden, ctypes.byref(result)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(result.pbData)


class TokenManager:
    def __init__(self) -> None:
        self.file_path = TOKEN_STORAGE_FILE

    def save_tokens(self, access_token: str, refresh_token: str, user_data: dict[str, Any] | None = None) -> None:
        # Giữ thông tin đăng nhập đã lưu để còn tự đăng nhập lại khi token hết hạn
        payload = self._credential_part()
        payload.update({
            "access_token": access_token,
            "refresh_token": refresh_token,
            "user_data": user_data or {},
            "saved_at": dt.datetime.utcnow().isoformat(),
        })
        if self._write(payload):
            logger.info("Saved authentication tokens locally.")

    def _credential_part(self) -> dict[str, Any]:
        data = self.load_tokens() or {}
        return {k: data[k] for k in _CREDENTIAL_KEYS if k in data}

    def _write(self, payload: dict[str, Any]) -> bool:
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.file_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
            return True
        except Exception as e:
            logger.error("Failed to write token storage: %s", e)
            return False

    def load_tokens(self) -> dict[str, Any] | None:
        if not self.file_path.exists():
            return None
        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error("Failed to load authentication tokens: %s", e)
            return None

    def clear_tokens(self) -> None:
        if self.file_path.exists():
            try:
                self.file_path.unlink()
                logger.info("Cleared local authentication tokens.")
            except Exception as e:
                logger.error("Failed to clear authentication tokens: %s", e)

    def clear_session(self) -> None:
        """Bỏ token hết hiệu lực nhưng giữ thông tin đăng nhập để đăng nhập lại tự động."""
        credentials = self._credential_part()
        if credentials:
            self._write(credentials)
        else:
            self.clear_tokens()

    def get_access_token(self) -> str | None:
        data = self.load_tokens()
        return data.get("access_token") if data else None

    def get_refresh_token(self) -> str | None:
        data = self.load_tokens()
        return data.get("refresh_token") if data else None

    def get_saved_user(self) -> dict[str, Any] | None:
        data = self.load_tokens()
        return data.get("user_data") if data else None

    def save_credentials(self, username: str, password: str) -> None:
        data = self.load_tokens() or {}
        for key in _CREDENTIAL_KEYS:
            data.pop(key, None)
        data["username"] = username
        if sys.platform == "win32":
            try:
                data["password_dpapi"] = base64.b64encode(_dpapi(password.encode("utf-8"), True)).decode("ascii")
            except OSError as e:
                logger.error("Could not encrypt password, not saving it: %s", e)
        else:
            data["password"] = password
        self._write(data)

    def get_credentials(self) -> tuple[str | None, str | None]:
        data = self.load_tokens() or {}
        username = data.get("username")
        if "password_dpapi" in data:
            try:
                password = _dpapi(base64.b64decode(data["password_dpapi"]), False).decode("utf-8")
            except (OSError, ValueError, AttributeError) as e:
                logger.warning("Saved password cannot be decrypted on this account: %s", e)
                return None, None
        else:
            password = data.get("password")  # tệp cũ lưu dạng chữ thường
        if username and password:
            return username, password
        return None, None
