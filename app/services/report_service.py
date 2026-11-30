from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from app.database.connection import session_scope
from app.repositories.flock_repository import FlockRepository, ProductionRecordRepository
from app.repositories.inventory_repository import InventoryTransactionRepository
from app.repositories.veterinary_repository import VeterinaryRecordRepository
from app.repositories.ai_repository import AISessionRepository, AIDetectionRepository
from app.config.settings import EXPORTS_DIR
from app.config.constants import (
    AISessionStatus, FlockStatus, InventoryTransactionType, VetRecordStatus,
)
from app.utils.logger import log_action, get_logger

logger = get_logger("report_service")

HEADER_FILL = PatternFill(start_color="2E7D32", end_color="2E7D32", fill_type="solid")
HEADER_FONT = Font(color="FFFFFF", bold=True)


@dataclass
class ReportFilter:
    date_from: dt.date | None = None
    date_to: dt.date | None = None
    flock_id: int | None = None
    barn_id: int | None = None


def _style_header(ws, row_idx: int = 1) -> None:
    for cell in ws[row_idx]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT


def _autosize(ws) -> None:
    for column_cells in ws.columns:
        length = max(len(str(cell.value)) if cell.value is not None else 0 for cell in column_cells)
        ws.column_dimensions[column_cells[0].column_letter].width = min(max(length + 2, 10), 45)


class ReportService:
    def __init__(self) -> None:
        self._flock_repo = FlockRepository()
        self._prod_repo = ProductionRecordRepository()
        self._txn_repo = InventoryTransactionRepository()
        self._vet_repo = VeterinaryRecordRepository()
        self._ai_repo = AISessionRepository()
        self._detection_repo = AIDetectionRepository()

    # ------------------------------------------------------------------
    def flock_report_data(self, filters: ReportFilter) -> list[dict]:
        with session_scope() as session:
            flocks = self._flock_repo.get_all(session)
            if filters.barn_id:
                flocks = [f for f in flocks if f.barn_id == filters.barn_id]
            if filters.flock_id:
                flocks = [f for f in flocks if f.id == filters.flock_id]
            rows = [{
                "Mã đàn": f.flock_code, "Tên đàn": f.name,
                "Chuồng": f.barn.code if f.barn else "-",
                "Số lượng ban đầu": f.initial_count, "Số lượng hiện tại": f.current_count,
                "Số chết": f.dead_count, "Tỷ lệ sống (%)": f.survival_rate,
                "Ngày nhập": f.start_date.isoformat(),
                "Trạng thái": FlockStatus.LABELS_VI.get(f.status, f.status),
            } for f in flocks]
            return rows

    def production_report_data(self, filters: ReportFilter) -> list[dict]:
        with session_scope() as session:
            since = filters.date_from or (dt.date.today() - dt.timedelta(days=30))
            records = self._prod_repo.get_since(session, since)
            if filters.date_to:
                records = [r for r in records if r.record_date <= filters.date_to]
            if filters.flock_id:
                records = [r for r in records if r.flock_id == filters.flock_id]
            rows = [{
                "Ngày": r.record_date.isoformat(), "Đàn": r.flock.flock_code if r.flock else r.flock_id,
                "Sản lượng trứng": r.egg_quantity, "Trọng lượng TB (kg)": r.average_weight,
                "Thức ăn tiêu thụ (kg)": r.feed_consumption,
            } for r in records]
            return rows

    def inventory_report_data(self, filters: ReportFilter) -> list[dict]:
        with session_scope() as session:
            txns = self._txn_repo.get_recent(session, limit=1000)
            if filters.date_from:
                txns = [t for t in txns if t.transaction_date >= filters.date_from]
            if filters.date_to:
                txns = [t for t in txns if t.transaction_date <= filters.date_to]
            rows = [{
                "Ngày": t.transaction_date.isoformat(),
                "Vật tư": t.item.name if t.item else t.item_id,
                "Loại giao dịch": InventoryTransactionType.LABELS_VI.get(t.transaction_type, t.transaction_type),
                "Số lượng": t.quantity,
                "Tham chiếu": t.reference or "", "Ghi chú": t.note or "",
            } for t in txns]
            return rows

    def veterinary_report_data(self, filters: ReportFilter) -> list[dict]:
        with session_scope() as session:
            records = self._vet_repo.get_all(session)
            if filters.flock_id:
                records = [r for r in records if r.flock_id == filters.flock_id]
            if filters.date_from:
                records = [r for r in records if r.diagnosis_date >= filters.date_from]
            if filters.date_to:
                records = [r for r in records if r.diagnosis_date <= filters.date_to]
            rows = [{
                "Ngày": r.diagnosis_date.isoformat(),
                "Đàn": r.flock.flock_code if r.flock else r.flock_id,
                "Bệnh": r.disease.name if r.disease else "-",
                "Triệu chứng": r.symptoms or "", "Điều trị": r.treatment or "",
                "Trạng thái": VetRecordStatus.LABELS_VI.get(r.status, r.status),
                "Nguồn": "AI phát hiện" if r.source == "AI_ANALYSIS" else "Thủ công",
            } for r in records]
            return rows

    def ai_report_data(self, filters: ReportFilter) -> list[dict]:
        with session_scope() as session:
            sessions = [
                s for s in self._ai_repo.get_all(session) if self._in_range(s.started_at, filters)
            ]
            if filters.flock_id:
                sessions = [s for s in sessions if s.flock_id == filters.flock_id]
            rows = [{
                "Tệp video": s.file_name, "Thời lượng (s)": s.duration,
                "Độ phân giải": s.resolution, "FPS": s.fps,
                "Bắt đầu": s.started_at.strftime("%Y-%m-%d %H:%M") if s.started_at else "",
                "Trạng thái": AISessionStatus.LABELS_VI.get(s.status, s.status), "Số cảnh báo": len(s.alerts), "Phiên bản model": s.model_version,
            } for s in sessions]
            return rows

    def density_accuracy_report_data(self, filters: ReportFilter) -> list[dict]:
        """
        Requirement 7: so sánh kết quả AI theo mật độ đàn (6, 10, 20, 30, 50 vịt/khung hình).

        Mật độ lấy từ số vịt tối đa trong một khung hình mà bộ phân tích ghi lại. Tỷ lệ bỏ sót cần
        nhãn thực tế (ground truth) nên để trống thay vì ước đoán.
        """
        buckets = [6, 10, 20, 30, 50]
        grouped: dict[int, list] = {b: [] for b in buckets}

        with session_scope() as db_session:
            for s in self._ai_repo.get_all(db_session):
                if not self._in_range(s.started_at, filters):
                    continue
                match = re.search(r"tối đa (\d+) vịt/khung", s.notes or "")
                if not match or int(match.group(1)) == 0:
                    continue
                count = int(match.group(1))
                grouped[min(buckets, key=lambda b: abs(b - count))].append(s)

            rows = []
            for b in buckets:
                sessions = grouped[b]
                detections = [d for s in sessions for d in s.detections]
                confs = [d.confidence for d in detections if d.confidence is not None]
                rows.append({
                    "Mật độ đàn (con/khung hình)": f"{b} con/khung",
                    "Số phiên phân tích": len(sessions),
                    "Số cá thể bất thường": len(detections),
                    "Độ tin cậy TB (cá thể bất thường)": f"{sum(confs) / len(confs):.1%}" if confs else "-",
                    "Tỷ lệ bỏ sót (Miss Rate)": "Cần nhãn thực tế" if sessions else "-",
                    "Ghi chú": (
                        "Mật độ gần nhất với nhóm này" if sessions
                        else "Chưa đủ dữ liệu thực tế để phân tích mật độ"
                    ),
                })
        return rows

    @staticmethod
    def _in_range(moment: dt.datetime | None, filters: ReportFilter) -> bool:
        if moment is None:
            return True
        day = moment.date()
        if filters.date_from and day < filters.date_from:
            return False
        return not (filters.date_to and day > filters.date_to)

    # ------------------------------------------------------------------
    def export_to_excel(self, actor: str, report_name: str, rows: list[dict]) -> str:
        wb = Workbook()
        ws = wb.active
        ws.title = report_name[:31] if report_name else "Report"

        if rows:
            headers = list(rows[0].keys())
            ws.append(headers)
            for row in rows:
                ws.append([row.get(h, "") for h in headers])
            _style_header(ws)
            _autosize(ws)
        else:
            ws.append(["Không có dữ liệu"])

        timestamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_name = "".join(c for c in report_name if c.isalnum() or c in ("_", "-")) or "report"
        output_path = EXPORTS_DIR / f"{safe_name}_{timestamp}.xlsx"
        wb.save(output_path)
        log_action(actor, "EXPORT_EXCEL", str(output_path))
        return str(output_path)
