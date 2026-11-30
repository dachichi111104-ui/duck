"""Việt hóa các nút chuẩn của Qt (Save/Cancel/Yes/No...) trong mọi hộp thoại."""
from __future__ import annotations

from PyQt6.QtCore import QTranslator
from PyQt6.QtWidgets import QApplication

_BUTTONS = {
    "OK": "Đồng ý",
    "Save": "Lưu",
    "Cancel": "Hủy",
    "Close": "Đóng",
    "Open": "Mở",
    "Apply": "Áp dụng",
    "Discard": "Bỏ thay đổi",
    "Yes": "Có",
    "No": "Không",
}


class VietnameseButtonTranslator(QTranslator):
    def translate(self, context, source_text, disambiguation=None, n=-1):
        if context == "QPlatformTheme":
            return _BUTTONS.get((source_text or "").replace("&", ""), "")
        return ""  # chuỗi rỗng = để Qt dùng văn bản gốc

    def isEmpty(self) -> bool:
        return False


def install_vietnamese_buttons(app: QApplication) -> QTranslator:
    translator = VietnameseButtonTranslator(app)
    app.installTranslator(translator)
    return translator
