from __future__ import annotations

from dataclasses import dataclass

from app.database.connection import session_scope
from app.database.models import User
from app.repositories.user_repository import UserRepository, RoleRepository
from app.utils.security import hash_password, verify_password
from app.utils.logger import log_action, get_logger
from app.config.constants import UserStatus, Roles, ROLE_MENU_PERMISSIONS

logger = get_logger("auth")

# Tài khoản demo (seed) dùng mật khẩu riêng ở máy trạm, còn server web demo dùng chung một mật khẩu.
# Chỉ áp dụng cho ĐÚNG tài khoản + ĐÚNG mật khẩu seed, không phải "cửa sau" cho mọi tài khoản.
DEMO_SEED_PASSWORDS = {
    "admin": "admin123",
    "manager": "manager123",
    "vet": "vet123",
    "staff": "staff123",
    "bs_lehoang": "vet123",
    "bs_a": "vet123",
    "bs_b": "vet123",
}
DEMO_WEB_PASSWORD = "password123"


@dataclass
class CurrentUser:
    id: int
    username: str
    full_name: str
    role_name: str

    def can_access(self, menu_key: str) -> bool:
        return menu_key in ROLE_MENU_PERMISSIONS.get(self.role_name, set())


class AuthError(Exception):
    pass


class AuthService:
    def __init__(self) -> None:
        self._user_repo = UserRepository()

    def login(self, username: str, password: str) -> CurrentUser:
        username = (username or "").strip()
        if not username or not password:
            raise AuthError("Vui lòng nhập đầy đủ tên đăng nhập và mật khẩu.")

        from app.sync.token_manager import TokenManager

        api_data, web_password = self._try_api_login(username, password)

        with session_scope() as session:
            user = self._user_repo.get_by_username(session, username)

            if user is not None and user.status != UserStatus.ACTIVE:
                logger.warning("Login blocked for disabled username=%s", username)
                raise AuthError("Tài khoản đã bị vô hiệu hóa. Vui lòng liên hệ quản trị viên.")

            if api_data:
                user_info = api_data.get("user") or {}
                role_name = user_info.get("role") or user_info.get("role_name")
                if user is None:
                    # Tạo bản ghi local cho tài khoản chỉ có trên web (để đăng nhập ngoại tuyến lần sau)
                    role_repo = RoleRepository()
                    # Server không trả vai trò -> cấp quyền thấp nhất, không mặc định ADMIN
                    role = role_repo.get_by_name(session, role_name or Roles.STAFF) \
                        or role_repo.get_by_name(session, Roles.STAFF)
                    if role is None:
                        raise AuthError("Cơ sở dữ liệu chưa có danh mục vai trò. Vui lòng khởi động lại ứng dụng.")
                    user = User(
                        username=username,
                        password_hash=hash_password(password),
                        full_name=user_info.get("full_name") or username,
                        email=user_info.get("email"),
                        phone=user_info.get("phone"),
                        role_id=role.id,
                        status=UserStatus.ACTIVE,
                        remote_id=user_info.get("id"),
                        sync_status="SYNCED",
                    )
                    session.add(user)
                    session.flush()
                    session.refresh(user, ["role"])
                elif not verify_password(password, user.password_hash):
                    # Mật khẩu vừa được server xác nhận -> cập nhật cho lần đăng nhập ngoại tuyến
                    user.password_hash = hash_password(password)
                mode = "Đăng nhập thành công qua API Web"
            else:
                if user is None or not self._verify_local(username, password, user.password_hash):
                    logger.warning("Failed login attempt for username=%s", username)
                    raise AuthError("Tên đăng nhập hoặc mật khẩu không đúng.")
                mode = "Đăng nhập thành công (Chế độ Ngoại tuyến)"

            current = CurrentUser(
                id=user.id, username=user.username, full_name=user.full_name,
                role_name=user.role.name if user.role else Roles.STAFF,
            )

        tokens = TokenManager()
        if not api_data:
            tokens.clear_tokens()  # không dùng lại token của phiên/tài khoản trước
        tokens.save_credentials(username, web_password)
        log_action(current.username, "LOGIN", mode)
        return current

    @staticmethod
    def _try_api_login(username: str, password: str) -> tuple[dict | None, str]:
        """Thử đăng nhập server web. Trả về (dữ liệu hoặc None, mật khẩu dùng để đồng bộ)."""
        from app.sync.api_client import APIClient

        api_client = APIClient()
        try:
            data = api_client.login(username, password)
            logger.info("API Login succeeded for username=%s", username)
            return data, password
        except ConnectionError:
            logger.info("API unavailable for username=%s, falling back to offline auth.", username)
            return None, password
        except Exception as exc:
            logger.warning("API login rejected for username=%s: %s", username, exc)

        if password == DEMO_SEED_PASSWORDS.get(username.lower()):
            try:
                data = api_client.login(username, DEMO_WEB_PASSWORD)
                logger.info("API Login succeeded with demo server credentials for username=%s.", username)
                return data, DEMO_WEB_PASSWORD
            except Exception as exc:
                logger.warning("API demo fallback failed for username=%s: %s", username, exc)
        return None, password

    @staticmethod
    def _verify_local(username: str, password: str, password_hash: str) -> bool:
        if verify_password(password, password_hash):
            return True
        # Dữ liệu cũ: hash local của tài khoản demo từng bị ghi đè bằng mật khẩu server web
        return (
            password == DEMO_SEED_PASSWORDS.get(username.lower())
            and verify_password(DEMO_WEB_PASSWORD, password_hash)
        )

    def logout(self, current_user: CurrentUser | None) -> None:
        if current_user:
            from app.sync.token_manager import TokenManager
            TokenManager().clear_tokens()
            log_action(current_user.username, "LOGOUT", "Đăng xuất")
