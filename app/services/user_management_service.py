from __future__ import annotations

from app.database.connection import session_scope
from app.database.models import User, Role, FlockEvent, InventoryTransaction
from app.repositories.user_repository import UserRepository, RoleRepository
from app.utils.security import hash_password, verify_password
from app.utils.validators import require_not_empty, ValidationError
from app.utils.logger import log_action, get_logger
from app.config.constants import UserStatus, Roles

logger = get_logger("user_mgmt_service")


class UserManagementService:
    def __init__(self) -> None:
        self._user_repo = UserRepository()
        self._role_repo = RoleRepository()

    def list_users(self) -> list[User]:
        with session_scope() as session:
            users = self._user_repo.get_all_with_roles(session)
            session.expunge_all()
            return users

    def list_roles(self) -> list[Role]:
        with session_scope() as session:
            roles = self._role_repo.get_all(session)
            session.expunge_all()
            return roles

    def create_user(self, actor: str, username: str, password: str, full_name: str,
                     role_id: int, phone: str = "", email: str = "") -> User:
        username = require_not_empty(username, "Tên đăng nhập")
        full_name = require_not_empty(full_name, "Họ tên")
        if not password or len(password) < 4:
            raise ValidationError("Mật khẩu phải có ít nhất 4 ký tự.")

        with session_scope() as session:
            if self._user_repo.get_by_username(session, username):
                raise ValidationError(f"Tên đăng nhập '{username}' đã tồn tại.")
            user = User(
                username=username, password_hash=hash_password(password), full_name=full_name,
                role_id=role_id, phone=phone, email=email, status=UserStatus.ACTIVE,
            )
            self._user_repo.add(session, user)
            session.expunge(user)
        log_action(actor, "CREATE_USER", username)
        return user

    def update_user(self, actor: str, user_id: int, **fields) -> User:
        with session_scope() as session:
            user = self._user_repo.get_by_id(session, user_id)
            if user is None:
                raise ValidationError("Không tìm thấy người dùng.")
            if "full_name" in fields:
                user.full_name = require_not_empty(fields["full_name"], "Họ tên")
            for key in ("phone", "email", "role_id", "status"):
                if key in fields:
                    setattr(user, key, fields[key])
            if fields.get("new_password"):
                if len(fields["new_password"]) < 4:
                    raise ValidationError("Mật khẩu phải có ít nhất 4 ký tự.")
                user.password_hash = hash_password(fields["new_password"])
            session.flush()
            session.expunge(user)
        log_action(actor, "UPDATE_USER", str(user_id))
        return user

    def delete_user(self, actor: str, user_id: int) -> None:
        with session_scope() as session:
            user = self._user_repo.get_by_id(session, user_id)
            if user is None:
                return
            if user.username == actor:
                raise ValidationError("Không thể xóa chính tài khoản đang đăng nhập.")
            referenced = (
                session.query(FlockEvent).filter(FlockEvent.created_by == user_id).first()
                or session.query(InventoryTransaction).filter(InventoryTransaction.created_by == user_id).first()
            )
            if referenced:
                raise ValidationError(
                    "Tài khoản đã có lịch sử thao tác nên không thể xóa. Hãy chuyển trạng thái sang 'Vô hiệu hóa'."
                )
            self._user_repo.delete(session, user)
        log_action(actor, "DELETE_USER", str(user_id))

    def change_password(self, user_id: int, current_password: str, new_password: str) -> None:
        """Người dùng tự đổi mật khẩu của mình (bắt buộc nhập đúng mật khẩu hiện tại)."""
        if not new_password or len(new_password) < 6:
            raise ValidationError("Mật khẩu mới phải có ít nhất 6 ký tự.")
        if new_password == current_password:
            raise ValidationError("Mật khẩu mới phải khác mật khẩu hiện tại.")
        with session_scope() as session:
            user = self._user_repo.get_by_id(session, user_id)
            if user is None:
                raise ValidationError("Không tìm thấy người dùng.")
            if not verify_password(current_password, user.password_hash):
                raise ValidationError("Mật khẩu hiện tại không đúng.")
            user.password_hash = hash_password(new_password)
            username = user.username
        log_action(username, "CHANGE_PASSWORD", str(user_id))

    def list_veterinarians(self) -> list[User]:
        """Return active users who have the VETERINARIAN role.
        If none found, returns all active users as fallback.
        """
        with session_scope() as session:
            users = self._user_repo.get_all_with_roles(session)
            vets = [
                u for u in users
                if u.status == UserStatus.ACTIVE and u.role and u.role.name == Roles.VETERINARIAN
            ]
            if not vets:
                vets = [u for u in users if u.status == UserStatus.ACTIVE]
            session.expunge_all()
            return vets
