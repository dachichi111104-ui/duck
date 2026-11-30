"""
Xuất PDF (tiếng Việt):

* Phiếu chẩn đoán AI của một phiên phân tích: thông tin video, đàn/chuồng, kết quả từng cá thể,
  ảnh bằng chứng và phần ký xác nhận của bác sĩ thú y.
* Bảng báo cáo tổng hợp (cùng dữ liệu với xuất Excel).
"""
from __future__ import annotations

import datetime as dt
import io
import os
from pathlib import Path
from xml.sax.saxutils import escape

import cv2
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.config.constants import AISessionStatus
from app.config.settings import REPORTS_DIR
from app.database.connection import session_scope
from app.database.models import AIAnalysisSession, AIAlert, Barn, Flock
from app.services.evidence_service import frame_at
from app.services.settings_service import SettingsService
from app.utils.logger import log_action
from app.utils.validators import ValidationError

GREEN = colors.HexColor("#2E7D32")
LIGHT = colors.HexColor("#E8F3E9")
MAX_EVIDENCE_IMAGES = 4

_FONT_CANDIDATES = [
    ("arial.ttf", "arialbd.ttf"),
    ("segoeui.ttf", "segoeuib.ttf"),
    ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
]
_FONT_DIRS = [
    Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/Library/Fonts"),
]


def _register_fonts() -> tuple[str, str]:
    """Đăng ký font có đủ dấu tiếng Việt (font mặc định của PDF không hiển thị được)."""
    if "WDF-Regular" in pdfmetrics.getRegisteredFontNames():
        return "WDF-Regular", "WDF-Bold"
    for directory in _FONT_DIRS:
        for regular, bold in _FONT_CANDIDATES:
            if (directory / regular).is_file() and (directory / bold).is_file():
                pdfmetrics.registerFont(TTFont("WDF-Regular", str(directory / regular)))
                pdfmetrics.registerFont(TTFont("WDF-Bold", str(directory / bold)))
                pdfmetrics.registerFontFamily("WDF-Regular", normal="WDF-Regular", bold="WDF-Bold")
                return "WDF-Regular", "WDF-Bold"
    raise ValidationError("Không tìm thấy font hỗ trợ tiếng Việt (Arial/Segoe UI/DejaVu) để xuất PDF.")


class PdfReportService:
    def __init__(self, output_dir: Path | None = None) -> None:
        self.output_dir = Path(output_dir) if output_dir else REPORTS_DIR

    # ------------------------------------------------------------------
    def _styles(self) -> dict[str, ParagraphStyle]:
        regular, bold = _register_fonts()
        base = ParagraphStyle("base", fontName=regular, fontSize=10, leading=14)
        return {
            "base": base,
            "small": ParagraphStyle("small", parent=base, fontSize=8, leading=11, textColor=colors.HexColor("#555555")),
            "cell": ParagraphStyle("cell", parent=base, fontSize=8, leading=10),
            "head": ParagraphStyle("head", parent=base, fontName=bold, fontSize=8, leading=10, textColor=colors.white),
            "title": ParagraphStyle("title", parent=base, fontName=bold, fontSize=16, leading=20, alignment=TA_CENTER, textColor=GREEN),
            "center": ParagraphStyle("center", parent=base, alignment=TA_CENTER),
            "h2": ParagraphStyle("h2", parent=base, fontName=bold, fontSize=11, leading=16, textColor=GREEN, spaceBefore=8, spaceAfter=4),
        }

    @staticmethod
    def _p(text, style) -> Paragraph:
        return Paragraph(escape("" if text is None else str(text)), style)

    def _grid(self, data: list[list], widths: list[float], styles, header: bool = True) -> Table:
        cells = [
            [self._p(v, styles["head"] if header and r == 0 else styles["cell"]) for v in row]
            for r, row in enumerate(data)
        ]
        table = Table(cells, colWidths=widths, repeatRows=1 if header else 0)
        commands = [
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C9D5CB")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]
        commands.append(("BACKGROUND", (0, 0), (-1, 0), GREEN) if header
                        else ("BACKGROUND", (0, 0), (0, -1), LIGHT))
        table.setStyle(TableStyle(commands))
        return table

    # ------------------------------------------------------------------
    def export_ai_diagnosis(self, actor: str, session_id: int) -> str:
        settings = SettingsService().load()
        with session_scope() as session:
            ai = session.get(AIAnalysisSession, session_id)
            if ai is None:
                raise ValidationError("Không tìm thấy phiên phân tích.")
            alerts = (session.query(AIAlert).filter(AIAlert.session_id == session_id)
                      .order_by(AIAlert.timestamp).all())
            flock = session.get(Flock, ai.flock_id) if ai.flock_id else None
            barn = session.get(Barn, ai.barn_id) if ai.barn_id else None
            confidences = {d.track_id: d.confidence for d in ai.detections if d.confidence is not None}
            session.expunge_all()

        styles = self._styles()
        story = [
            self._p(settings["farm_name"], styles["center"]),
        ]
        contact = " • ".join(x for x in (settings.get("address"), settings.get("phone")) if x)
        if contact:
            story.append(self._p(contact, styles["center"]))
        story += [
            Spacer(1, 4 * mm),
            self._p("PHIẾU CHẨN ĐOÁN HÀNH VI VỊT BẰNG AI", styles["title"]),
            self._p(f"Phiên phân tích #{ai.id} • Lập ngày {dt.datetime.now():%d/%m/%Y %H:%M}", styles["center"]),
            self._p("1. Thông tin phân tích", styles["h2"]),
        ]
        info = [
            ["Tệp video", ai.file_name],
            ["Thời điểm phân tích", f"{ai.completed_at or ai.started_at:%d/%m/%Y %H:%M}" if (ai.completed_at or ai.started_at) else "-"],
            ["Thời lượng / Độ phân giải", f"{ai.duration:.1f} giây / {ai.resolution or '-'}" if ai.duration else (ai.resolution or "-")],
            ["Đàn vịt", f"{flock.flock_code} — {flock.name}" if flock else "Không gắn đàn"],
            ["Chuồng", barn.name if barn else "Không gắn chuồng"],
            ["Mô hình", ai.model_version],
            ["Người xuất phiếu", actor],
        ]
        story.append(self._grid(info, [48 * mm, 126 * mm], styles, header=False))

        story.append(self._p("2. Kết luận của hệ thống", styles["h2"]))
        if ai.status == AISessionStatus.FAILED:
            conclusion = f"Phiên phân tích THẤT BẠI, không có kết luận. {ai.notes or ''}"
        elif alerts:
            ducks = len({a.track_id for a in alerts})
            conclusion = (
                f"Phát hiện {len(alerts)} đợt cảnh báo LẬT NGỬA / bất động bất thường trên {ducks} cá thể "
                "(theo mã bám vết). Đề nghị cách ly theo dõi và để bác sĩ thú y kiểm tra trực tiếp.")
        else:
            conclusion = "Không phát hiện hành vi lật ngửa trong video. Tiếp tục giám sát định kỳ."
        story.append(self._p(conclusion, styles["base"]))
        if "PLACEHOLDER" in (ai.model_version or "") or "SIMULATED" in (ai.model_version or ""):
            story.append(self._p("LƯU Ý: phiên này là dữ liệu mô phỏng, không phải kết quả của mô hình thật.", styles["base"]))

        if alerts:
            rows = [["STT", "Track ID", "Từ giây", "Độ tin cậy TB", "Mô tả"]]
            for index, alert in enumerate(alerts, start=1):
                confidence = confidences.get(alert.track_id)
                rows.append([
                    index, alert.track_id, f"{alert.timestamp:.1f}" if alert.timestamp is not None else "-",
                    f"{confidence:.0%}" if confidence is not None else "-", alert.description,
                ])
            story += [self._p("3. Các đợt cảnh báo", styles["h2"]),
                      self._grid(rows, [10 * mm, 18 * mm, 17 * mm, 22 * mm, 107 * mm], styles)]

            images = self._evidence_flowables(ai.video_path, alerts, styles)
            story.append(self._p("4. Ảnh bằng chứng", styles["h2"]))
            if images:
                story += images
            else:
                story.append(self._p("Không còn tệp video trên máy này nên không trích được ảnh.", styles["base"]))

        signature = Table([[
            self._p("Người lập phiếu\n(ký, ghi rõ họ tên)", styles["center"]),
            self._p("Bác sĩ thú y xác nhận\n(ký, ghi rõ họ tên)", styles["center"]),
        ]], colWidths=[87 * mm, 87 * mm], rowHeights=[28 * mm])
        signature.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story += [
            Spacer(1, 6 * mm),
            self._p("Kết quả AI chỉ mang tính hỗ trợ sàng lọc (suy luận từ vị trí chân và thân vịt trong video), "
                    "không thay thế chẩn đoán của bác sĩ thú y.", styles["small"]),
            Spacer(1, 4 * mm),
            KeepTogether([signature]),
        ]

        path = self._path(f"Phieu_chan_doan_AI_{ai.id}")
        self._build(path, story, A4)
        log_action(actor, "EXPORT_PDF_AI", str(path))
        return str(path)

    def _evidence_flowables(self, video_path: str, alerts, styles) -> list:
        blocks = []
        for alert in alerts[:MAX_EVIDENCE_IMAGES]:
            # +0.5s: lấy khung nằm trong đợt cảnh báo thay vì đúng thời điểm vừa bắt đầu
            frame = frame_at(video_path, (alert.timestamp or 0.0) + 0.5)
            if frame is None:
                continue
            height, width = frame.shape[:2]
            if max(height, width) > 1000:
                scale = 1000 / max(height, width)
                frame = cv2.resize(frame, (int(width * scale), int(height * scale)))
                height, width = frame.shape[:2]
            ok, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            if not ok:
                continue
            box = min(120 * mm / width, 85 * mm / height)
            blocks.append(KeepTogether([
                Image(io.BytesIO(buffer.tobytes()), width=width * box, height=height * box),
                self._p(f"Track #{alert.track_id} — khung hình quanh giây {alert.timestamp or 0:.1f}", styles["small"]),
                Spacer(1, 3 * mm),
            ]))
        return blocks

    # ------------------------------------------------------------------
    def export_table(self, actor: str, report_name: str, rows: list[dict]) -> str:
        if not rows:
            raise ValidationError("Không có dữ liệu để xuất.")
        styles = self._styles()
        settings = SettingsService().load()
        headers = list(rows[0].keys())
        data = [headers] + [["" if row.get(h) is None else row.get(h) for h in headers] for row in rows]
        page = landscape(A4)
        usable = page[0] - 24 * mm
        lengths = [min(max(len(str(r[i])) for r in data), 40) + 4 for i in range(len(headers))]
        widths = [usable * n / sum(lengths) for n in lengths]
        story = [
            self._p(settings["farm_name"], styles["center"]),
            self._p(report_name.upper(), styles["title"]),
            self._p(f"Xuất ngày {dt.datetime.now():%d/%m/%Y %H:%M} bởi {actor} • {len(rows)} dòng", styles["center"]),
            Spacer(1, 5 * mm),
            self._grid(data, widths, styles),
        ]
        safe = "".join(c for c in report_name if c.isalnum() or c in ("_", "-")) or "report"
        path = self._path(safe)
        self._build(path, story, page)
        log_action(actor, "EXPORT_PDF", str(path))
        return str(path)

    # ------------------------------------------------------------------
    def _path(self, stem: str) -> Path:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        return self.output_dir / f"{stem}_{dt.datetime.now():%Y%m%d_%H%M%S}.pdf"

    def _build(self, path: Path, story: list, page_size) -> None:
        regular, _ = _register_fonts()

        def footer(canvas, document):
            canvas.setFont(regular, 8)
            canvas.setFillColor(colors.HexColor("#777777"))
            canvas.drawRightString(page_size[0] - 12 * mm, 8 * mm, f"DUCK AI • Trang {document.page}")

        document = SimpleDocTemplate(
            str(path), pagesize=page_size, leftMargin=12 * mm, rightMargin=12 * mm,
            topMargin=12 * mm, bottomMargin=14 * mm, title=path.stem,
        )
        document.build(story, onFirstPage=footer, onLaterPages=footer)
