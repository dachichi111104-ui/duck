from __future__ import annotations

from PyQt6.QtWidgets import QDialog, QFormLayout, QLineEdit, QDialogButtonBox, QMessageBox

from app.services.user_management_service import UserManagementService
from app.utils.validators import ValidationError


class ChangePasswordDialog(QDialog):
    def __init__(self, current_user, parent=None):
        super().__init__(parent)
        self.current_user = current_user
        self._service = UserManagementService()
        self.setWindowTitle("Đổi mật khẩu")
        self.setMinimumWidth(360)

        form = QFormLayout(self)
        self.current_input = self._password_field()
        self.new_input = self._password_field()
        self.confirm_input = self._password_field()
        form.addRow("Mật khẩu hiện tại *", self.current_input)
        form.addRow("Mật khẩu mới *", self.new_input)
        form.addRow("Nhập lại mật khẩu mới *", self.confirm_input)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    @staticmethod
    def _password_field() -> QLineEdit:
        field = QLineEdit()
        field.setEchoMode(QLineEdit.EchoMode.Password)
        return field

    def _save(self) -> None:
        if self.new_input.text() != self.confirm_input.text():
            QMessageBox.warning(self, "Không thể lưu", "Hai lần nhập mật khẩu mới không khớp.")
            return
        try:
            self._service.change_password(
                self.current_user.id, self.current_input.text(), self.new_input.text())
        except ValidationError as exc:
            QMessageBox.warning(self, "Không thể lưu", str(exc))
            return
        QMessageBox.information(
            self, "Đổi mật khẩu",
            "Đã đổi mật khẩu trên máy trạm này.\nNếu dùng đồng bộ web, mật khẩu trên web được quản lý riêng.")
        self.accept()
