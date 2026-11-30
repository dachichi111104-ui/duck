from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QTableWidget, QTableWidgetItem, QAbstractItemView, QHeaderView


def build_table(headers: list[str]) -> QTableWidget:
    """Create a QTableWidget pre-configured with the app's standard table UX
    (sorting, alternating rows, full-row selection, stretched last column)."""
    table = QTableWidget()
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    # Chưa sắp xếp theo cột nào cho tới khi người dùng bấm tiêu đề: giữ đúng thứ tự dữ liệu trả về
    table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
    table.setSortingEnabled(True)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(34)
    table.horizontalHeader().setStretchLastSection(True)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return table


def fit_table_height(table: QTableWidget, max_rows: int = 15) -> None:
    """Dynamically set QTableWidget minimum height based on row count
    so it expands inside parent QScrollArea without nested scrollbars or row clipping."""
    header_h = table.horizontalHeader().height() or 32
    row_h = table.verticalHeader().defaultSectionSize() or 34
    row_count = max(1, min(table.rowCount(), max_rows))
    total_h = header_h + (row_count * row_h) + 12
    table.setMinimumHeight(total_h)


def set_row(table: QTableWidget, row: int, values: list, row_data=None) -> None:
    """Ghi một dòng. Các dòng phải được ghi lần lượt từ 0 tới rowCount()-1.

    Bảng đang bật sắp xếp sẽ dời dòng ngay khi đặt ô, làm dữ liệu lẫn sang dòng khác, nên tạm
    tắt sắp xếp từ dòng đầu và bật lại sau dòng cuối.
    """
    if row == 0 and table.isSortingEnabled():
        table.setProperty("restoreSorting", True)
        table.setSortingEnabled(False)
    for col, value in enumerate(values):
        item = QTableWidgetItem(str(value) if value is not None else "")
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        if col == 0 and row_data is not None:
            item.setData(Qt.ItemDataRole.UserRole, row_data)
        table.setItem(row, col, item)
    if row == table.rowCount() - 1:
        _fit_columns(table)
        if table.property("restoreSorting"):
            table.setProperty("restoreSorting", False)
            table.setSortingEnabled(True)


def _fit_columns(table: QTableWidget, minimum: int = 72, maximum: int = 280) -> None:
    """Nới cột theo nội dung (có giới hạn) để tên đàn, thời gian... không bị cắt cụt."""
    table.resizeColumnsToContents()
    for column in range(table.columnCount()):
        table.setColumnWidth(column, min(max(table.columnWidth(column), minimum), maximum))


def get_row_data(table: QTableWidget, row: int):
    item = table.item(row, 0)
    return item.data(Qt.ItemDataRole.UserRole) if item else None
