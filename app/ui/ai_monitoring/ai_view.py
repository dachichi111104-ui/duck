"""
AI Monitoring & Detection View.
Giao diện Chuyên nghiệp Môn Đồ án Chuyên ngành — Hệ thống Trang trại Vịt Thông minh
Kiến trúc: YOLOv8n Object Detection (than, chan) + BoT-SORT Tracking + Spatial-Temporal Rules

Modules:
- Tab 1: Phân tích Video / Camera (Màn hình kép Input / Output độc lập, bộ điều khiển riêng biệt, cuộn trang mượt mà, phân tích thời gian thực).
- Tab 2: Giám sát nhiều chuồng (3 video mô phỏng camera, nhận diện model thật, lọc 5+ khung liên tiếp).
- Tab 3: Lịch sử Nhận diện & Phân tích.
- Tab 4: Đánh giá & Ma trận Nhầm lẫn (Confusion Matrix).
"""
from __future__ import annotations

import datetime as dt
import time
import threading
from pathlib import Path
from PyQt6.QtCore import Qt, QTimer, QSize, QUrl, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap, QFont, QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTabWidget,
    QFileDialog, QFrame, QMessageBox, QGridLayout, QComboBox, QScrollArea,
    QSizePolicy, QSlider, QHeaderView, QTableWidget, QTableWidgetItem,
    QStackedWidget, QCheckBox
)
import cv2
import numpy as np

from app.config.settings import BASE_DIR, VIDEOS_DIR, EVIDENCE_DIR
from app.services.ai_analysis_service import AIAnalysisService
from app.ai.video_processor import extract_metadata, generate_thumbnail, is_supported_video
from app.ui.components.table_helpers import build_table, set_row, fit_table_height
from app.ui.components.empty_state import EmptyState
from app.ui.components.status_badge import StatusBadge
from app.ui.components.icons import get_icon
from app.ui.ai_monitoring.webcam_dialog import WebcamRecorderDialog
from app.ui.ai_monitoring.multi_barn_widget import MultiBarnSimulationWidget
from app.ui.ai_monitoring.track_detail_dialog import TrackDetailDialog
from app.ui.ai_monitoring.clip_replay_dialog import ClipReplayDialog
from app.services.clip_service import Clip, describe_signals, mark_inside
from app.ai.live_detector import DuckCVDetector
from app.services.settings_service import SettingsService
from app.services.pdf_report_service import PdfReportService
from app.utils.validators import ValidationError
from app.config.constants import AISessionStatus


class AIMonitoringView(QWidget):
    # (đường dẫn video, id phiên hoặc None nếu lỗi) - phát từ luồng nền, xử lý ở luồng giao diện
    _session_saved = pyqtSignal(str, object)

    def __init__(self, current_user, parent=None):
        super().__init__(parent)
        self.current_user = current_user
        self._service = AIAnalysisService()
        self._selected_video_path: str | None = None
        self._current_session_result = None
        self._last_session_id = None
        self._db_saved_for_current_video = False
        self._session_saved.connect(self._on_session_saved)

        # Thông số video
        self.fps: float = 25.0
        self.total_frames: int = 0
        self.video_w: int = 0
        self.video_h: int = 0

        # Trạng thái phát Video Đầu Vào (Input)
        self.input_cap: cv2.VideoCapture | None = None
        self.input_frame_idx: int = 0
        self.input_is_playing: bool = False
        self.input_speed: float = 1.0
        self.input_timer = QTimer(self)
        self.input_timer.timeout.connect(self._on_input_timer_tick)

        # Trạng thái xử lý AI Output
        self.ai_cap: cv2.VideoCapture | None = None
        self.ai_frame_idx: int = 0
        self.ai_is_playing: bool = False
        self.ai_speed: float = 0.5  # Mặc định 0.5x để quan sát rõ chuyển động
        self.ai_timer = QTimer(self)
        self.ai_timer.timeout.connect(self._on_ai_timer_tick)

        # Khởi tạo mô hình AI Detector (YOLOv8n + BoT-SORT). Lật ngửa: nghi vấn >= 1.0s, cảnh báo đỏ >= 2.5s.
        model_path = BASE_DIR / "duckai_package" / "best.pt"
        tracker_path = BASE_DIR / "duckai_package" / "configs" / "duck_botsort.yaml"
        self.detector = DuckCVDetector(
            model_path=model_path,
            tracker_config=tracker_path,
            conf_thresh=0.30,
            suspect_sec=1.0,
            alert_sec=2.5
        )

        self._live_log: dict[int, dict[int, dict]] = {}  # track_id -> khung -> mẫu, để phát lại clip

        # Trạng thái Âm thanh cảnh báo & Lưu bằng chứng & Bộ lọc
        self.sound_alert_enabled: bool = True
        self.last_beep_time: float = 0.0
        self.current_ai_frame: np.ndarray | None = None
        self.current_input_frame: np.ndarray | None = None
        self.last_stats: dict = {}
        self.evidence_dir: Path = EVIDENCE_DIR
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.auto_saved_first_alert: bool = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)

        self.analysis_tab = QWidget()
        self.multi_barn_tab = QWidget()
        self.history_tab = QWidget()
        self.matrix_tab = QWidget()

        self.tabs.addTab(self.analysis_tab, "Phân tích Video / Camera")
        self.tabs.addTab(self.multi_barn_tab, "Giám sát nhiều chuồng")
        self.tabs.addTab(self.history_tab, "Lịch sử Nhận diện && Phân tích")
        self.tabs.addTab(self.matrix_tab, "Đánh giá && Ma trận Nhầm lẫn (Confusion Matrix)")

        self._build_analysis_tab()
        self._build_multi_barn_tab()
        self._build_history_tab()
        self._build_matrix_tab()

        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.refresh()

    def _on_tab_changed(self, index: int) -> None:
        if index != 0:
            self._pause_input_video()
            if self.ai_is_playing:
                self._pause_ai_video()
        if index != 1 and hasattr(self, "multi_barn_widget"):
            self.multi_barn_widget.stop()

    def shutdown(self) -> None:
        """Dừng mọi video/luồng nhận diện (khi rời màn hình hoặc đăng xuất)."""
        self._pause_input_video()
        if self.ai_is_playing:
            self._pause_ai_video()
        self.multi_barn_widget.stop()

    def hideEvent(self, event):
        super().hideEvent(event)
        if not event.spontaneous():  # chuyển sang màn hình khác (không phải thu nhỏ cửa sổ)
            self.shutdown()

    # =========================================================================
    # TAB 1: PHÂN TÍCH VIDEO / CAMERA (DUAL VIEWPORTS & INDEPENDENT CONTROLS)
    # =========================================================================

    def _build_analysis_tab(self) -> None:
        outer_layout = QVBoxLayout(self.analysis_tab)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        # Thanh cuộn chính cho toàn bộ nội dung Tab 1
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setObjectName("Tab1ScrollArea")
        outer_layout.addWidget(scroll)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(10, 8, 10, 10)
        content_layout.setSpacing(10)

        # 1. BẢNG BỐI CẢNH NÔNG TRẠI & NÚT CHỌN NGUỒN VIDEO
        top_card = QFrame()
        top_card.setObjectName("Card")
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(14, 10, 14, 10)
        top_layout.setSpacing(8)

        # Hàng 1: Nút nguồn video & Chế độ demo nhanh
        r1_lay = QHBoxLayout()
        r1_lay.setSpacing(10)

        self.webcam_btn = QPushButton(" Quay trực tiếp bằng Camera")
        self.webcam_btn.setIcon(get_icon("fa5s.camera", color="#FFFFFF"))
        self.webcam_btn.setFixedHeight(36)
        self.webcam_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.webcam_btn.setStyleSheet("background-color: #16A34A; color: #FFFFFF; font-weight: 700; border-radius: 8px; padding: 4px 14px;")
        self.webcam_btn.setToolTip("Mở webcam máy tính, quay một đoạn clip và tự động phân tích phát hiện Bệnh Lật Ngửa")
        self.webcam_btn.clicked.connect(self._open_webcam_recorder)
        r1_lay.addWidget(self.webcam_btn)

        self.upload_btn = QPushButton(" Tải video từ máy tính...")
        self.upload_btn.setIcon(get_icon("fa5s.folder-open", color="#15803D"))
        self.upload_btn.setFixedHeight(36)
        self.upload_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.upload_btn.setStyleSheet("background-color: #FFFFFF; color: #15803D; border: 1.5px solid #16A34A; font-weight: 700; border-radius: 8px; padding: 4px 14px;")
        self.upload_btn.setToolTip("Chọn một tệp video (MP4/AVI/MOV) để theo dõi hành vi và phát hiện Bệnh Lật Ngửa")
        self.upload_btn.clicked.connect(self._choose_video)
        r1_lay.addWidget(self.upload_btn)

        r1_lay.addStretch()

        lbl_std_badge = QLabel("Lật ngửa: nghi vấn ≥ 1,0s • cảnh báo đỏ ≥ 2,5s")
        lbl_std_badge.setStyleSheet("font-size: 11px; font-weight: 700; color: #15803D; background-color: #DCFCE7; border: 1px solid #86EFAC; border-radius: 6px; padding: 5px 12px;")
        lbl_std_badge.setToolTip("Chuẩn khoa học cho Lật ngửa: Cửa sổ trượt 30 khung hình (~1.5s, flip_ratio ≥ 70%) xác nhận hành vi và tích lũy ≥ 2.5s chuyển trạng thái cảnh báo nguy cấp")
        r1_lay.addWidget(lbl_std_badge)

        top_layout.addLayout(r1_lay)

        # Hàng 2: Chọn Đàn & Chuồng + Nút Bệnh án Thú y
        r2_lay = QHBoxLayout()
        r2_lay.setSpacing(10)

        flock_lbl = QLabel("<b>Đàn vịt:</b>")
        flock_lbl.setStyleSheet("font-size: 11px;")
        r2_lay.addWidget(flock_lbl)
        self.flock_combo = QComboBox()
        self.flock_combo.setStyleSheet("font-size: 11px; padding: 3px 8px;")
        self.flock_combo.setMinimumWidth(180)
        r2_lay.addWidget(self.flock_combo)

        barn_lbl = QLabel("<b>Chuồng nuôi:</b>")
        barn_lbl.setStyleSheet("font-size: 11px;")
        r2_lay.addWidget(barn_lbl)
        self.barn_combo = QComboBox()
        self.barn_combo.setStyleSheet("font-size: 11px; padding: 3px 8px;")
        self.barn_combo.setMinimumWidth(180)
        r2_lay.addWidget(self.barn_combo)

        r2_lay.addStretch()
        top_layout.addLayout(r2_lay)

        # Hàng thao tác với kết quả (chỉ hiện khi có kết quả)
        r2_lay = QHBoxLayout()
        r2_lay.setSpacing(10)
        r2_lay.addStretch()

        # Nút tạo bệnh án thú y khi phát hiện vịt bệnh
        self.vet_suggest_btn = QPushButton(" Tạo hồ sơ bệnh án thú y nháp")
        self.vet_suggest_btn.setIcon(get_icon("fa5s.notes-medical", color="#FFFFFF"))
        self.vet_suggest_btn.setFixedHeight(32)
        self.vet_suggest_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.vet_suggest_btn.setStyleSheet("background-color: #DC2626; color: #FFFFFF; font-weight: 700; border-radius: 6px; padding: 4px 12px;")
        self.vet_suggest_btn.clicked.connect(self._open_veterinary_form)
        self.vet_suggest_btn.hide()
        r2_lay.addWidget(self.vet_suggest_btn)

        self.track_detail_btn = QPushButton(" Xem chi tiết theo cá thể")
        self.track_detail_btn.setIcon(get_icon("fa5s.list-ul", color="#FFFFFF"))
        self.track_detail_btn.setFixedHeight(32)
        self.track_detail_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.track_detail_btn.setStyleSheet("background-color: #2E7D32; color: #FFFFFF; font-weight: 700; border-radius: 6px; padding: 4px 12px;")
        self.track_detail_btn.clicked.connect(self._open_track_detail_dialog)
        self.track_detail_btn.hide()
        r2_lay.addWidget(self.track_detail_btn)

        self.pdf_btn = QPushButton(" Xuất phiếu chẩn đoán PDF")
        self.pdf_btn.setIcon(get_icon("fa5s.file-pdf", color="#FFFFFF"))
        self.pdf_btn.setFixedHeight(32)
        self.pdf_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pdf_btn.setStyleSheet("background-color: #1D4ED8; color: #FFFFFF; font-weight: 700; border-radius: 6px; padding: 4px 12px;")
        self.pdf_btn.clicked.connect(lambda: self._export_session_pdf(self._last_session_id))
        self.pdf_btn.hide()
        r2_lay.addWidget(self.pdf_btn)

        self.session_status_lbl = QLabel()
        self.session_status_lbl.setStyleSheet("font-size: 11px; color: #68736B;")
        self.session_status_lbl.setWordWrap(True)

        top_layout.addLayout(r2_lay)
        top_layout.addWidget(self.session_status_lbl)
        content_layout.addWidget(top_card)

        # 2. KHU VỰC 2 MÀN HÌNH VIDEO CHIẾU LỚN SONG SONG (DUAL VIEWPORTS)
        screens_layout = QHBoxLayout()
        screens_layout.setSpacing(12)

        # ---------------- KHUNG TRÁI: VIDEO GỐC INPUT ----------------
        left_card = QFrame()
        left_card.setObjectName("Card")
        lc_layout = QVBoxLayout(left_card)
        lc_layout.setContentsMargins(12, 10, 12, 10)
        lc_layout.setSpacing(8)

        # Header khung trái
        left_header = QHBoxLayout()
        left_icon = QLabel()
        left_icon.setPixmap(get_icon("fa5s.video", color="#15803D").pixmap(QSize(16, 16)))
        left_header.addWidget(left_icon)
        lbl_left_title = QLabel("1. Video Đầu Vào Gốc (Input Chưa Xử Lý)")
        lbl_left_title.setStyleSheet("font-size: 13px; font-weight: 700; color: #0F5132;")
        left_header.addWidget(lbl_left_title, 1)

        self.lbl_input_badge = QLabel("Chưa chọn file")
        self.lbl_input_badge.setStyleSheet("background-color: #F1F5F9; color: #64748B; font-size: 11px; font-weight: 600; padding: 2px 10px; border-radius: 10px; border: 1px solid #E2E8F0;")
        left_header.addWidget(self.lbl_input_badge)
        lc_layout.addLayout(left_header)

        # Stack Viewport trái
        self.stack_input = QStackedWidget()
        self.stack_input.setStyleSheet("background-color: #0B0F19; border: 1px solid #1E293B; border-radius: 10px;")
        self.stack_input.setMinimumHeight(500)

        # Page 0: Chờ
        empty_in = QWidget()
        empty_in_l = QVBoxLayout(empty_in)
        empty_in_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_in_l.setSpacing(8)
        icon_in_empty = QLabel()
        icon_in_empty.setPixmap(get_icon("fa5s.file-video", color="#94A3B8").pixmap(QSize(56, 56)))
        icon_in_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_in_l.addWidget(icon_in_empty)
        lbl_in_empty_t = QLabel("CHƯA CÓ VIDEO ĐẦU VÀO")
        lbl_in_empty_t.setStyleSheet("font-size: 13px; font-weight: 700; color: #E2E8F0;")
        lbl_in_empty_t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_in_l.addWidget(lbl_in_empty_t)
        lbl_in_empty_s = QLabel("Nhấn 'Tải video từ máy tính' hoặc 'Quay trực tiếp' ở trên để nạp video đàn vịt")
        lbl_in_empty_s.setStyleSheet("font-size: 11px; color: #94A3B8;")
        lbl_in_empty_s.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_in_l.addWidget(lbl_in_empty_s)
        self.stack_input.addWidget(empty_in)

        # Page 1: Màn hình chiếu video gốc
        self.lbl_input_screen = QLabel()
        self.lbl_input_screen.setStyleSheet("background-color: #0B0F19; border-radius: 8px;")
        self.lbl_input_screen.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_input_screen.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.lbl_input_screen.setScaledContents(False)
        self.stack_input.addWidget(self.lbl_input_screen)

        lc_layout.addWidget(self.stack_input, 1)

        # Thông số video trái
        self.lbl_input_footer = QLabel("Thông số: Chưa nạp video")
        self.lbl_input_footer.setStyleSheet("font-size: 11px; color: #64748B;")
        lc_layout.addWidget(self.lbl_input_footer)

        # Cụm điều khiển riêng biệt khung Input (2 hàng thoáng đãng, không bị co ép)
        in_ctrl_frame = QFrame()
        in_ctrl_frame.setStyleSheet("background-color: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px;")
        ic_layout = QVBoxLayout(in_ctrl_frame)
        ic_layout.setContentsMargins(10, 8, 10, 8)
        ic_layout.setSpacing(6)

        # Hàng 1: Nút Phát/Dừng và Seekbar dòng thời gian rộng rãi
        ic_r1 = QHBoxLayout()
        ic_r1.setSpacing(8)

        self.btn_in_play = QPushButton(" Phát")
        self.btn_in_play.setIcon(get_icon("fa5s.play", color="#FFFFFF"))
        self.btn_in_play.setFixedWidth(100)
        self.btn_in_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_in_play.setStyleSheet("background-color: #16A34A; color: #FFFFFF; font-size: 11px; font-weight: 700; border-radius: 6px; padding: 5px;")
        self.btn_in_play.clicked.connect(self._toggle_input_play)
        ic_r1.addWidget(self.btn_in_play)

        self.btn_in_stop = QPushButton(" Dừng")
        self.btn_in_stop.setIcon(get_icon("fa5s.stop", color="#475569"))
        self.btn_in_stop.setFixedWidth(70)
        self.btn_in_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_in_stop.setStyleSheet("background-color: #FFFFFF; color: #334155; border: 1px solid #CBD5E1; font-size: 11px; font-weight: 600; border-radius: 6px; padding: 5px;")
        self.btn_in_stop.clicked.connect(self._stop_input_video)
        ic_r1.addWidget(self.btn_in_stop)

        self.slider_in_time = QSlider(Qt.Orientation.Horizontal)
        self.slider_in_time.setRange(0, 100)
        self.slider_in_time.setValue(0)
        # actionTriggered bắt cả kéo, click vào rãnh và phím mũi tên; không chạy khi code tự setValue
        self.slider_in_time.actionTriggered.connect(
            lambda _: self._on_input_seek_moved(self.slider_in_time.sliderPosition()))
        ic_r1.addWidget(self.slider_in_time, 1)

        self.lbl_in_time = QLabel("00:00 / 00:00")
        self.lbl_in_time.setStyleSheet("font-size: 11px; font-weight: 700; color: #0F5132; min-width: 85px;")
        ic_r1.addWidget(self.lbl_in_time)
        ic_layout.addLayout(ic_r1)

        # Hàng 2: Thanh trượt điều chỉnh tốc độ phát
        ic_r2 = QHBoxLayout()
        ic_r2.setSpacing(8)

        lbl_in_spd_title = QLabel("Tốc độ phát:")
        lbl_in_spd_title.setStyleSheet("font-size: 11px; font-weight: 600; color: #475569;")
        ic_r2.addWidget(lbl_in_spd_title)

        self.slider_in_speed = QSlider(Qt.Orientation.Horizontal)
        self.slider_in_speed.setRange(25, 200)  # 0.25x - 2.0x
        self.slider_in_speed.setValue(100)      # 100 = 1.0x
        self.slider_in_speed.setSingleStep(25)
        self.slider_in_speed.setPageStep(25)
        self.slider_in_speed.valueChanged.connect(self._on_input_slider_speed_changed)
        ic_r2.addWidget(self.slider_in_speed, 1)

        self.lbl_in_speed_val = QLabel("1.00x (Gốc)")
        self.lbl_in_speed_val.setStyleSheet("font-size: 11px; font-weight: 700; color: #16A34A; min-width: 80px;")
        ic_r2.addWidget(self.lbl_in_speed_val)
        ic_layout.addLayout(ic_r2)

        lc_layout.addWidget(in_ctrl_frame)
        screens_layout.addWidget(left_card, 1)

        # ---------------- KHUNG PHẢI: KẾT QUẢ AI OUTPUT ----------------
        right_card = QFrame()
        right_card.setObjectName("Card")
        rc_layout = QVBoxLayout(right_card)
        rc_layout.setContentsMargins(12, 10, 12, 10)
        rc_layout.setSpacing(8)

        # Header khung phải
        right_header = QHBoxLayout()
        right_icon = QLabel()
        right_icon.setPixmap(get_icon("fa5s.brain", color="#15803D").pixmap(QSize(16, 16)))
        right_header.addWidget(right_icon)
        lbl_right_title = QLabel("2. Kết Quả AI Phân Tích (Output Thời Gian Thực)")
        lbl_right_title.setStyleSheet("font-size: 13px; font-weight: 700; color: #0F5132;")
        right_header.addWidget(lbl_right_title, 1)

        self.lbl_output_badge = QLabel("Chưa phân tích")
        self.lbl_output_badge.setStyleSheet("background-color: #F1F5F9; color: #64748B; font-size: 11px; font-weight: 600; padding: 2px 10px; border-radius: 10px; border: 1px solid #E2E8F0;")
        right_header.addWidget(self.lbl_output_badge)
        rc_layout.addLayout(right_header)

        # Stack Viewport phải
        self.stack_output = QStackedWidget()
        self.stack_output.setStyleSheet("background-color: #0B0F19; border: 1px solid #1E293B; border-radius: 10px;")
        self.stack_output.setMinimumHeight(500)

        # Page 0: Chờ kích hoạt
        empty_out = QWidget()
        empty_out_l = QVBoxLayout(empty_out)
        empty_out_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_out_l.setSpacing(8)
        icon_out_empty = QLabel()
        icon_out_empty.setPixmap(get_icon("fa5s.microchip", color="#16A34A").pixmap(QSize(56, 56)))
        icon_out_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_out_l.addWidget(icon_out_empty)
        lbl_out_empty_t = QLabel("SẴN SÀNG PHÂN TÍCH THỊ GIÁC MÁY TÍNH")
        lbl_out_empty_t.setStyleSheet("font-size: 13px; font-weight: 700; color: #E2E8F0;")
        lbl_out_empty_t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_out_l.addWidget(lbl_out_empty_t)
        lbl_out_empty_s = QLabel("Video gốc bên trái đang phát. Nhấn nút xanh '[Bắt Đầu Phân Tích AI]' bên dưới để nhận diện thời gian thực.")
        lbl_out_empty_s.setStyleSheet("font-size: 11px; color: #94A3B8;")
        lbl_out_empty_s.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_out_empty_s.setWordWrap(True)
        empty_out_l.addWidget(lbl_out_empty_s)
        self.stack_output.addWidget(empty_out)

        # Page 1: Màn hình chiếu video AI Output
        self.lbl_output_screen = QLabel()
        self.lbl_output_screen.setStyleSheet("background-color: #0B0F19; border-radius: 8px;")
        self.lbl_output_screen.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_output_screen.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.lbl_output_screen.setScaledContents(False)
        self.stack_output.addWidget(self.lbl_output_screen)

        rc_layout.addWidget(self.stack_output, 1)

        # Thông số video phải
        self.lbl_output_footer = QLabel("Trạng thái: Đang chờ lệnh kích hoạt AI")
        self.lbl_output_footer.setStyleSheet("font-size: 11px; color: #64748B;")
        rc_layout.addWidget(self.lbl_output_footer)

        # Cụm điều khiển riêng biệt khung AI Output (2 hàng thoáng đãng)
        ai_ctrl_frame = QFrame()
        ai_ctrl_frame.setStyleSheet("background-color: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px;")
        ac_layout = QVBoxLayout(ai_ctrl_frame)
        ac_layout.setContentsMargins(10, 8, 10, 8)
        ac_layout.setSpacing(6)

        # Hàng 1: Nút Phân tích, Dừng, Đồng bộ và Seekbar dòng thời gian rộng rãi
        ac_r1 = QHBoxLayout()
        ac_r1.setSpacing(8)

        self.btn_ai_play = QPushButton(" Bắt Đầu Phân Tích")
        self.btn_ai_play.setIcon(get_icon("fa5s.play", color="#FFFFFF"))
        self.btn_ai_play.setFixedWidth(160)
        self.btn_ai_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ai_play.setStyleSheet("background-color: #16A34A; color: #FFFFFF; font-size: 11px; font-weight: 700; border-radius: 6px; padding: 5px;")
        self.btn_ai_play.clicked.connect(self._toggle_ai_play)
        ac_r1.addWidget(self.btn_ai_play)

        self.btn_ai_stop = QPushButton(" Dừng")
        self.btn_ai_stop.setIcon(get_icon("fa5s.stop", color="#475569"))
        self.btn_ai_stop.setFixedWidth(70)
        self.btn_ai_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ai_stop.setStyleSheet("background-color: #FFFFFF; color: #334155; border: 1px solid #CBD5E1; font-size: 11px; font-weight: 600; border-radius: 6px; padding: 5px;")
        self.btn_ai_stop.clicked.connect(self._stop_ai_video)
        ac_r1.addWidget(self.btn_ai_stop)

        self.btn_ai_sync = QPushButton(" Đồng Bộ")
        self.btn_ai_sync.setIcon(get_icon("fa5s.sync-alt", color="#15803D"))
        self.btn_ai_sync.setToolTip("Nhảy về cùng khung hình với Video Input bên trái")
        self.btn_ai_sync.setFixedWidth(85)
        self.btn_ai_sync.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ai_sync.setStyleSheet("background-color: #FFFFFF; color: #334155; border: 1px solid #CBD5E1; font-size: 11px; font-weight: 600; border-radius: 6px; padding: 5px;")
        self.btn_ai_sync.clicked.connect(self._sync_ai_with_input)
        ac_r1.addWidget(self.btn_ai_sync)

        self.slider_ai_time = QSlider(Qt.Orientation.Horizontal)
        self.slider_ai_time.setRange(0, 100)
        self.slider_ai_time.setValue(0)
        self.slider_ai_time.actionTriggered.connect(
            lambda _: self._on_ai_seek_moved(self.slider_ai_time.sliderPosition()))
        ac_r1.addWidget(self.slider_ai_time, 1)

        self.lbl_ai_time = QLabel("00:00 / 00:00")
        self.lbl_ai_time.setStyleSheet("font-size: 11px; font-weight: 700; color: #0F5132; min-width: 85px;")
        ac_r1.addWidget(self.lbl_ai_time)
        ac_layout.addLayout(ac_r1)

        # Hàng 2: Thanh trượt điều chỉnh tốc độ AI
        ac_r2 = QHBoxLayout()
        ac_r2.setSpacing(8)

        lbl_ai_spd_title = QLabel("Tốc độ AI:")
        lbl_ai_spd_title.setStyleSheet("font-size: 11px; font-weight: 600; color: #475569;")
        ac_r2.addWidget(lbl_ai_spd_title)

        self.slider_ai_speed = QSlider(Qt.Orientation.Horizontal)
        self.slider_ai_speed.setRange(25, 100)  # 0.25x - 1.0x
        self.slider_ai_speed.setValue(50)      # 50 = 0.5x
        self.slider_ai_speed.setSingleStep(25)
        self.slider_ai_speed.setPageStep(25)
        self.slider_ai_speed.valueChanged.connect(self._on_ai_slider_speed_changed)
        ac_r2.addWidget(self.slider_ai_speed, 1)

        self.lbl_ai_speed_val = QLabel("0.50x (Khuyên dùng)")
        self.lbl_ai_speed_val.setStyleSheet("font-size: 11px; font-weight: 700; color: #16A34A; min-width: 140px;")
        ac_r2.addWidget(self.lbl_ai_speed_val)
        ac_layout.addLayout(ac_r2)

        rc_layout.addWidget(ai_ctrl_frame)
        screens_layout.addWidget(right_card, 1)

        content_layout.addLayout(screens_layout)

        # 3. KHU VỰC SỐ LIỆU ĐO ĐẠC & CHÚ GIẢI (BOTTOM SECTION)
        bottom_layout = QHBoxLayout()
        bottom_layout.setSpacing(12)

        # THẺ TRÁI: GIẢI THÍCH KÝ HIỆU & BOUNDING BOX
        legend_card = QFrame()
        legend_card.setObjectName("Card")
        leg_layout = QVBoxLayout(legend_card)
        leg_layout.setContentsMargins(14, 12, 14, 12)
        leg_layout.setSpacing(8)

        leg_title_box = QHBoxLayout()
        leg_icon = QLabel()
        leg_icon.setPixmap(get_icon("fa5s.info-circle", color="#15803D").pixmap(QSize(16, 16)))
        leg_title_box.addWidget(leg_icon)
        lbl_leg_t = QLabel("GIẢI THÍCH KÝ HIỆU & MÀU SẮC TRÊN BOUNDING BOX")
        lbl_leg_t.setStyleSheet("font-size: 12px; font-weight: 700; color: #0F5132;")
        leg_title_box.addWidget(lbl_leg_t, 1)
        leg_layout.addLayout(leg_title_box)

        legend_html = """
        <div style="font-size: 12px; line-height: 1.5; color: #334155;">
            <div style="margin-bottom: 5px;">
                <span style="background-color: #DCFCE7; color: #166534; border: 1px solid #86EFAC; padding: 2px 8px; border-radius: 10px; font-weight: 700;">VIỀN XANH LÁ</span> 
                <b>Vịt bình thường:</b> Chân ở dưới thân, vận động hoặc nằm nghỉ tự nhiên.
            </div>
            <div style="margin-bottom: 5px;">
                <span style="background-color: #FEE2E2; color: #991B1B; border: 1px solid #FCA5A5; padding: 2px 8px; border-radius: 10px; font-weight: 700;">VIỀN ĐỎ RỰC</span> 
                <b>Vịt bất thường (Cảnh báo lật ngửa):</b> Chân chổng lên trời xác nhận qua cửa sổ trượt 30 frames và tích lũy &ge; 2.5s báo đỏ nguy cấp.
            </div>
            <div style="margin-bottom: 5px;">
                <span style="background-color: #FEF3C7; color: #92400E; border: 1px solid #FCD34D; padding: 2px 8px; border-radius: 10px; font-weight: 700;">VIỀN VÀNG CAM (THÂN)</span>
                <b>Nghi vấn:</b> Tích lũy &ge; 1.0s nhưng chưa tới 2.5s (chưa phát âm báo).
            </div>
            <div style="margin-bottom: 6px;">
                <span style="background-color: #FFEDD5; color: #9A3412; border: 1px solid #FDBA74; padding: 2px 8px; border-radius: 10px; font-weight: 700;">VIỀN CAM (CHÂN)</span>
                <b>Chân vịt (chan):</b> Đo độ dang chân (Span) và chênh lệch trục Y so với thân.
            </div>
            <div style="border-top: 1px solid #E2E8F0; padding-top: 6px; color: #1E293B;">
                <b>Cấu trúc thẻ nhãn:</b> <code>[ID: #X | TRẠNG THÁI | Conf%] (Thời gian ngửa)</code><br>
                • <b>ID #X:</b> Mã bám vết BoT-SORT • <b>Conf%:</b> Độ tin cậy mạng YOLOv8n.
            </div>
        </div>
        """
        lbl_legend = QLabel(legend_html)
        lbl_legend.setWordWrap(True)
        leg_layout.addWidget(lbl_legend)
        bottom_layout.addWidget(legend_card, 5)

        # THẺ PHẢI: BẢNG SỐ LIỆU ĐO LƯỜNG REALTIME
        table_card = QFrame()
        table_card.setObjectName("Card")
        tc_layout = QVBoxLayout(table_card)
        tc_layout.setContentsMargins(14, 12, 14, 12)
        tc_layout.setSpacing(8)

        tbl_title_box = QHBoxLayout()
        tbl_icon = QLabel()
        tbl_icon.setPixmap(get_icon("fa5s.table", color="#15803D").pixmap(QSize(16, 16)))
        tbl_title_box.addWidget(tbl_icon)
        lbl_tbl_t = QLabel("BẢNG SỐ LIỆU ĐO LƯỜNG TỪNG CÁ THỂ (REAL-TIME METRICS)")
        lbl_tbl_t.setStyleSheet("font-size: 12px; font-weight: 700; color: #0F5132;")
        tbl_title_box.addWidget(lbl_tbl_t)
        tbl_title_box.addStretch()
        tc_layout.addLayout(tbl_title_box)
        # Hàng nút riêng để màn hình 1366px không phải cuộn ngang
        tbl_title_box = QHBoxLayout()

        # NÚT BỘ LỌC BẤT THƯỜNG
        self.chk_filter_abnormal = QCheckBox("Chỉ xem bất thường (Cam/Đỏ)")
        self.chk_filter_abnormal.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_filter_abnormal.setStyleSheet("""
            QCheckBox {
                font-size: 11px;
                font-weight: 700;
                color: #C2410C;
                background-color: #FFEDD5;
                border: 1px solid #FDBA74;
                padding: 4px 8px;
                border-radius: 6px;
            }
            QCheckBox:hover { background-color: #FED7AA; }
        """)
        self.chk_filter_abnormal.toggled.connect(self._render_tracks_table)
        tbl_title_box.addWidget(self.chk_filter_abnormal)

        # NÚT BẬT TẮT ÂM THANH CẢNH BÁO
        self.btn_sound_toggle = QPushButton(" Âm báo: BẬT")
        self.btn_sound_toggle.setIcon(get_icon("fa5s.volume-up", color="#15803D"))
        self.btn_sound_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sound_toggle.setStyleSheet("""
            QPushButton {
                background-color: #DCFCE7;
                color: #15803D;
                border: 1px solid #86EFAC;
                font-size: 11px;
                font-weight: 700;
                padding: 4px 10px;
                border-radius: 6px;
            }
            QPushButton:hover { background-color: #BBF7D0; }
        """)
        self.btn_sound_toggle.clicked.connect(self._toggle_sound_alert)
        tbl_title_box.addWidget(self.btn_sound_toggle)

        # NÚT LƯU ẢNH BẰNG CHỨNG
        self.btn_export_evidence = QPushButton(" Lưu bằng chứng")
        self.btn_export_evidence.setIcon(get_icon("fa5s.camera", color="#1E293B"))
        self.btn_export_evidence.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_evidence.setStyleSheet("""
            QPushButton {
                background-color: #F1F5F9;
                color: #1E293B;
                border: 1px solid #CBD5E1;
                font-size: 11px;
                font-weight: 700;
                padding: 4px 10px;
                border-radius: 6px;
            }
            QPushButton:hover { background-color: #E2E8F0; }
        """)
        self.btn_export_evidence.clicked.connect(self._export_evidence_snapshot)
        tbl_title_box.addWidget(self.btn_export_evidence)
        tbl_title_box.addStretch()

        tc_layout.addLayout(tbl_title_box)

        self.table_tracks = QTableWidget()
        self.table_tracks.setColumnCount(7)
        self.table_tracks.setHorizontalHeaderLabels([
            "Mã Cá Thể", "Chẩn Đoán Sức Khỏe", "Tín Hiệu Lật (1-5)", "Độ Tin Cậy", "Thời Gian Ngửa",
            "Tỷ Lệ Dang Chân", "Tọa Độ Tâm (X, Y)"
        ])
        self.table_tracks.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_tracks.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_tracks.setToolTip("Bấm đúp vào một cá thể để tạm dừng và phát lại clip kèm 5 tín hiệu")
        self.table_tracks.itemDoubleClicked.connect(lambda item: self._replay_live_row(item.row()))
        header_view = self.table_tracks.horizontalHeader()
        header_view.setMinimumSectionSize(95)
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header_view.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        header_view.setSectionResizeMode(6, QHeaderView.ResizeMode.Interactive)

        # Cài đặt độ rộng chuẩn từng cột: "Chẩn Đoán Sức Khỏe" rộng 175px tuyệt đối không bao giờ bị đè chữ
        self.table_tracks.setColumnWidth(0, 85)   # Mã Cá Thể
        self.table_tracks.setColumnWidth(1, 175)  # Chẩn Đoán Sức Khỏe
        self.table_tracks.setColumnWidth(2, 230)  # Tín Hiệu Lật
        self.table_tracks.setColumnWidth(3, 95)   # Độ Tin Cậy
        self.table_tracks.setColumnWidth(4, 115)  # Thời Gian Ngửa
        self.table_tracks.setColumnWidth(5, 125)  # Tỷ Lệ Dang Chân
        self.table_tracks.setColumnWidth(6, 125)  # Tọa Độ Tâm (X, Y)

        self.table_tracks.verticalHeader().setVisible(False)
        self.table_tracks.setAlternatingRowColors(True)
        self.table_tracks.setMinimumHeight(160)
        self.table_tracks.setMaximumHeight(220)
        self.table_tracks.setStyleSheet("""
            QHeaderView::section {
                background-color: #F1F5F9;
                color: #1E293B;
                border: 1px solid #CBD5E1;
                padding: 6px 4px;
                font-size: 11px;
                font-weight: 700;
                min-height: 28px;
            }
            QTableWidget::item {
                padding: 4px;
            }
        """)
        tc_layout.addWidget(self.table_tracks)

        bottom_layout.addWidget(table_card, 6)
        content_layout.addLayout(bottom_layout)

        # 4. THẺ THÔNG TIN PIPELINE VÀ METADATA TỔNG HỢP
        meta_card = QFrame()
        meta_card.setObjectName("Card")
        mc_layout = QHBoxLayout(meta_card)
        mc_layout.setContentsMargins(14, 10, 14, 10)
        mc_layout.setSpacing(14)

        from app.ai.ai_service import RealAIService
        is_real = isinstance(self._service._ai_service, RealAIService)
        status_txt = "MODEL THẬT (YOLOv8n + BoT-SORT ACTIVE)" if is_real else "MODEL MÔ PHỎNG"
        tone_txt = "success" if is_real else "warning"

        mc_layout.addWidget(StatusBadge(status_txt, tone=tone_txt))
        self.lbl_pipeline_summary = QLabel(
            "<b>Đích nhận diện:</b> Bệnh Lật Ngửa / Té ngã / Co giật  •  "
            "<b>Quy tắc:</b> Không gian (Tọa độ Y, Tỷ lệ dang chân) + Thời gian tích lũy"
        )
        self.lbl_pipeline_summary.setStyleSheet("font-size: 11px; color: #475569;")
        mc_layout.addWidget(self.lbl_pipeline_summary, 1)

        content_layout.addWidget(meta_card)

        scroll.setWidget(content)

    # ==================== ĐIỀU KHIỂN & PHÁT VIDEO ====================

    def _open_webcam_recorder(self) -> None:
        dlg = WebcamRecorderDialog(parent=self)
        dlg.video_recorded.connect(self._on_video_selected)
        dlg.exec()

    def _choose_video(self) -> None:
        start_dir = str(VIDEOS_DIR) if VIDEOS_DIR.exists() else str(BASE_DIR)
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn Video phân tích AI Bệnh Lật Ngửa", start_dir, "Video Files (*.mp4 *.avi *.mov *.mkv *.wmv)"
        )
        if not path:
            return
        if not is_supported_video(path):
            QMessageBox.warning(
                self,
                "Định dạng không hỗ trợ",
                "Vui lòng chọn tệp video hợp lệ (MP4, AVI, MOV, MKV, WMV)."
            )
            return
        self._on_video_selected(path)

    def _on_video_selected(self, path: str) -> None:
        # Mở thử TRƯỚC: tệp hỏng thì giữ nguyên video đang làm việc
        input_cap = cv2.VideoCapture(path)
        ai_cap = cv2.VideoCapture(path)
        if not input_cap.isOpened() or not ai_cap.isOpened():
            input_cap.release()
            ai_cap.release()
            QMessageBox.critical(self, "Lỗi mở video", f"Không thể giải mã tệp video:\n{path}")
            return

        self._pause_input_video()
        self._pause_ai_video()
        self.btn_ai_play.setText(" Bắt Đầu Phân Tích")
        for old_cap in (self.input_cap, self.ai_cap):
            if old_cap is not None:
                old_cap.release()
        self.input_cap, self.ai_cap = input_cap, ai_cap

        self._selected_video_path = path
        file_name = Path(path).name
        self._db_saved_for_current_video = False
        self._last_session_id = None
        self.current_input_frame = None

        fps = self.input_cap.get(cv2.CAP_PROP_FPS)
        self.fps = fps if 0 < fps < 1000 else 25.0
        total = int(self.input_cap.get(cv2.CAP_PROP_FRAME_COUNT))
        self.total_frames = total if total > 0 else 100
        self.video_w = int(self.input_cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.video_h = int(self.input_cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

        self.slider_in_time.setRange(0, max(0, self.total_frames - 1))
        self.slider_in_time.setValue(0)
        self.slider_ai_time.setRange(0, max(0, self.total_frames - 1))
        self.slider_ai_time.setValue(0)

        self.input_frame_idx = 0
        self.ai_frame_idx = 0
        self._reset_detector()
        self.auto_saved_first_alert = False  # video mới: cho phép tự lưu ảnh bằng chứng lần cảnh báo đầu tiên
        self.last_stats = {}
        self.current_ai_frame = None

        self.lbl_input_badge.setText(file_name)
        note_text = ""
        if file_name.startswith("_annotated_"):
            note_text = " (⚠️ Tệp chứa nhãn vẽ sẵn từ lần xuất trước)"

        self.lbl_input_footer.setText(
            f"Độ phân giải: {self.video_w}x{self.video_h} px  •  FPS: {self.fps:.1f}  •  Tổng frames: {self.total_frames}{note_text}"
        )
        tot_text = self._fmt_time(self.total_frames / self.fps)
        self.lbl_in_time.setText(f"00:00 / {tot_text}")
        self.lbl_ai_time.setText(f"00:00 / {tot_text}")

        # 1. BÊN TRÁI: BẬT VÀ TỰ ĐỘNG CHẠY NGAY VIDEO GỐC INPUT
        self.stack_input.setCurrentIndex(1)
        self._start_input_video()

        # 2. BÊN PHẢI: Ở TRẠNG THÁI CHỜ KÍCH HOẠT PHÂN TÍCH
        self.stack_output.setCurrentIndex(0)
        self.lbl_output_badge.setText("Sẵn sàng phân tích")
        self.lbl_output_badge.setStyleSheet("background-color: #F1F5F9; color: #64748B; font-size: 11px; font-weight: 600; padding: 2px 10px; border-radius: 10px; border: 1px solid #E2E8F0;")
        self.lbl_output_footer.setText("Trạng thái: Nhấn '[Bắt Đầu Phân Tích]' để mô hình AI phát hiện và chẩn đoán")
        self.lbl_output_footer.setStyleSheet("font-size: 11px; color: #64748B;")
        self.table_tracks.setRowCount(0)
        self.vet_suggest_btn.hide()
        self.track_detail_btn.hide()
        self.pdf_btn.hide()
        self.session_status_lbl.clear()

    # ==================== ĐIỀU KHIỂN VIDEO INPUT GỐC ====================

    def _toggle_input_play(self):
        if not self.input_cap or not self.input_cap.isOpened():
            self._choose_video()
            return
        if self.input_is_playing:
            self._pause_input_video()
        else:
            self._start_input_video()

    def _start_input_video(self):
        if not self.input_cap or not self.input_cap.isOpened():
            return
        self.input_is_playing = True
        self.btn_in_play.setText(" Tạm Dừng")
        self.btn_in_play.setIcon(get_icon("fa5s.pause", color="#FFFFFF"))
        self.btn_in_play.setStyleSheet("background-color: #DC2626; color: #FFFFFF; font-size: 11px; font-weight: 700; border-radius: 6px; padding: 5px;")
        self._update_input_timer_interval()
        self.input_timer.start()

    def _pause_input_video(self):
        self.input_is_playing = False
        self.btn_in_play.setText(" Phát")
        self.btn_in_play.setIcon(get_icon("fa5s.play", color="#FFFFFF"))
        self.btn_in_play.setStyleSheet("background-color: #16A34A; color: #FFFFFF; font-size: 11px; font-weight: 700; border-radius: 6px; padding: 5px;")
        self.input_timer.stop()

    def _stop_input_video(self):
        self.input_timer.stop()
        self.input_is_playing = False
        self.btn_in_play.setText(" Phát")
        self.btn_in_play.setIcon(get_icon("fa5s.play", color="#FFFFFF"))
        self.btn_in_play.setStyleSheet("background-color: #16A34A; color: #FFFFFF; font-size: 11px; font-weight: 700; border-radius: 6px; padding: 5px;")
        self.input_frame_idx = 0
        self.slider_in_time.setValue(0)
        if self.input_cap and self.input_cap.isOpened():
            self.input_cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            self._render_current_input_frame()

    def _on_input_seek_moved(self, value: int):
        if not self.input_cap or not self.input_cap.isOpened():
            return
        self.input_frame_idx = value
        self.input_cap.set(cv2.CAP_PROP_POS_FRAMES, value)
        self._render_current_input_frame()

    def _on_input_slider_speed_changed(self, value: int):
        self.input_speed = max(0.25, min(2.0, value / 100.0))
        tag = " (Gốc)" if abs(self.input_speed - 1.0) < 0.05 else ""
        self.lbl_in_speed_val.setText(f"{self.input_speed:.2f}x{tag}")
        if self.input_is_playing:
            self._update_input_timer_interval()

    def _update_input_timer_interval(self):
        target_fps = max(1.0, self.fps * self.input_speed)
        interval_ms = max(10, int(1000.0 / target_fps))
        self.input_timer.setInterval(interval_ms)

    def _on_input_timer_tick(self):
        if not self.input_cap or not self.input_cap.isOpened():
            self._pause_input_video()
            return
        if self.slider_in_time.isSliderDown():  # người dùng đang kéo thanh tua
            return
        ret, frame = self.input_cap.read()
        if not ret:
            self.input_cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            self.input_frame_idx = 0
            ret, frame = self.input_cap.read()
            if not ret:
                self._stop_input_video()
                return

        # POS_FRAMES sau khi read() là chỉ số khung KẾ TIẾP -> khung vừa đọc là POS-1
        self.input_frame_idx = max(0, int(self.input_cap.get(cv2.CAP_PROP_POS_FRAMES)) - 1)
        self.slider_in_time.setValue(self.input_frame_idx)
        self._display_input_frame(frame)

    def _render_current_input_frame(self):
        if not self.input_cap or not self.input_cap.isOpened():
            return
        self.input_cap.set(cv2.CAP_PROP_POS_FRAMES, self.input_frame_idx)
        ret, frame = self.input_cap.read()
        if ret:
            self._display_input_frame(frame)

    def _display_input_frame(self, raw_frame: np.ndarray):
        cur_sec = self.input_frame_idx / self.fps if self.fps > 0 else 0.0
        tot_sec = self.total_frames / self.fps if self.fps > 0 else 0.0
        self.lbl_in_time.setText(f"{self._fmt_time(cur_sec)} / {self._fmt_time(tot_sec)}")

        self.current_input_frame = raw_frame
        self._show_frame(raw_frame, self.lbl_input_screen, self.stack_input)

    def _show_frame(self, bgr_frame: np.ndarray, label: QLabel, viewport: QStackedWidget):
        """Co giãn 1 khung hình BGR vừa khung nhìn (không chạy lại AI)."""
        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
        pixmap = QPixmap.fromImage(qimg).scaled(
            max(10, viewport.width() - 4), max(10, viewport.height() - 4),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        label.setPixmap(pixmap)

    # ==================== ĐIỀU KHIỂN VIDEO AI OUTPUT ====================

    def _toggle_ai_play(self):
        if not self.ai_cap or not self.ai_cap.isOpened():
            self._choose_video()
            return
        if self.ai_is_playing:
            self._pause_ai_video()
        else:
            self._start_ai_video()

    def _start_ai_video(self):
        if not self.ai_cap or not self.ai_cap.isOpened():
            return
        self.stack_output.setCurrentIndex(1)
        self.ai_is_playing = True
        self.btn_ai_play.setText(" Tạm Dừng Phân Tích")
        self.btn_ai_play.setIcon(get_icon("fa5s.pause", color="#FFFFFF"))
        self.btn_ai_play.setStyleSheet("background-color: #DC2626; color: #FFFFFF; font-size: 11px; font-weight: 700; border-radius: 6px; padding: 5px;")
        self._update_ai_timer_interval()
        self.ai_timer.start()

        # Lưu phiên vào cơ sở dữ liệu nếu chưa lưu
        if not self._db_saved_for_current_video and self._selected_video_path:
            self._save_session_to_database_async()

    def _save_session_to_database_async(self):
        """Lưu phiên phân tích vào Database SQLite trong luồng nền để không làm đơ giao diện."""
        # Đọc giá trị widget ở luồng giao diện; đánh dấu ngay để Tạm dừng/Tiếp tục không tạo phiên trùng
        path = self._selected_video_path
        metadata = getattr(self, "_current_metadata", None)
        flock_id = self.flock_combo.currentData()
        barn_id = self.barn_combo.currentData()
        actor = self.current_user.username
        self._db_saved_for_current_video = True
        self.session_status_lbl.setText(
            "Đang phân tích toàn bộ video ở chế độ nền để lưu phiên, cảnh báo và hồ sơ...")

        def _worker():
            session_id = None
            try:
                session = self._service.run_analysis(
                    actor=actor,
                    video_path=path,
                    metadata=metadata or extract_metadata(path),
                    flock_id=flock_id,
                    barn_id=barn_id,
                )
                session_id = session.id
            except Exception as e:
                print(f"[AIMonitoringView WARNING] Không thể ghi nhận session DB: {e}")
            try:
                self._session_saved.emit(path, session_id)
            except RuntimeError:  # màn hình đã bị đóng trong lúc đang phân tích
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_session_saved(self, path: str, session_id) -> None:
        is_current = path == self._selected_video_path
        if session_id is None:
            if is_current:
                self._db_saved_for_current_video = False  # lỗi: cho phép thử lại
                self.session_status_lbl.setText("Không lưu được phiên phân tích (xem log). Nhấn phân tích để thử lại.")
            return
        if is_current:
            self._last_session_id = session_id
            summary = self._service.get_session(session_id)
            failed = summary is not None and summary.status == AISessionStatus.FAILED
            if failed:
                self._db_saved_for_current_video = False
            self.session_status_lbl.setText(
                f"Phiên #{session_id}: {summary.notes}" if summary else f"Đã lưu phiên #{session_id}.")
            self.track_detail_btn.show()
            self.pdf_btn.setVisible(not failed)
            if self._service.find_vet_draft(session_id):
                self.vet_suggest_btn.setText(" Xem bệnh án nháp do AI tạo")
                self.vet_suggest_btn.show()
        self._refresh_history()

    def _pause_ai_video(self):
        self.ai_is_playing = False
        self.btn_ai_play.setText(" Tiếp Tục Phân Tích")
        self.btn_ai_play.setIcon(get_icon("fa5s.play", color="#FFFFFF"))
        self.btn_ai_play.setStyleSheet("background-color: #16A34A; color: #FFFFFF; font-size: 11px; font-weight: 700; border-radius: 6px; padding: 5px;")
        self.ai_timer.stop()

    def _stop_ai_video(self):
        self.ai_timer.stop()
        self.ai_is_playing = False
        self.btn_ai_play.setText(" Bắt Đầu Phân Tích")
        self.btn_ai_play.setIcon(get_icon("fa5s.play", color="#FFFFFF"))
        self.btn_ai_play.setStyleSheet("background-color: #16A34A; color: #FFFFFF; font-size: 11px; font-weight: 700; border-radius: 6px; padding: 5px;")
        self.ai_frame_idx = 0
        self.slider_ai_time.setValue(0)
        self._reset_detector()
        if self.ai_cap and self.ai_cap.isOpened():
            self.ai_cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            if self.stack_output.currentIndex() == 1:
                self._render_current_ai_frame()

    def _sync_ai_with_input(self):
        """Đồng bộ vị trí khung hình AI với khung hình Video Input bên trái."""
        if not self.ai_cap or not self.ai_cap.isOpened():
            return
        if self.current_ai_frame is not None and self.input_frame_idx == self.ai_frame_idx:
            self.stack_output.setCurrentIndex(1)  # đã đúng khung: phân tích lại sẽ cộng dồn thời gian
            return
        if abs(self.input_frame_idx - self.ai_frame_idx) > 1:
            self._reset_detector()  # nhảy khung: bộ đếm/tracker cũ không còn hợp lệ
        self.ai_frame_idx = self.input_frame_idx
        self.ai_cap.set(cv2.CAP_PROP_POS_FRAMES, self.ai_frame_idx)
        self.slider_ai_time.setValue(self.ai_frame_idx)
        if not self.ai_is_playing:
            self.stack_output.setCurrentIndex(1)
            self._render_current_ai_frame()

    def _on_ai_seek_moved(self, value: int):
        if not self.ai_cap or not self.ai_cap.isOpened():
            return
        self._reset_detector()  # tua video: xóa tracker và bộ đếm thời gian để không cộng dồn sai
        self.ai_frame_idx = value
        self.ai_cap.set(cv2.CAP_PROP_POS_FRAMES, value)
        self.stack_output.setCurrentIndex(1)
        self._render_current_ai_frame()

    def _on_ai_slider_speed_changed(self, value: int):
        self.ai_speed = max(0.25, min(1.0, value / 100.0))
        tag = " (Khuyên dùng)" if abs(self.ai_speed - 0.5) < 0.05 else (" (Chuẩn)" if abs(self.ai_speed - 1.0) < 0.05 else "")
        self.lbl_ai_speed_val.setText(f"{self.ai_speed:.2f}x{tag}")
        if self.ai_is_playing:
            self._update_ai_timer_interval()

    def _update_ai_timer_interval(self):
        target_fps = max(1.0, self.fps * self.ai_speed)
        interval_ms = max(10, int(1000.0 / target_fps))
        self.ai_timer.setInterval(interval_ms)

    def _on_ai_timer_tick(self):
        if not self.ai_cap or not self.ai_cap.isOpened():
            self._pause_ai_video()
            return
        if self.slider_ai_time.isSliderDown():  # người dùng đang kéo thanh tua
            return
        ret, frame = self.ai_cap.read()
        if not ret:
            self.ai_cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            self.ai_frame_idx = 0
            self._reset_detector()
            ret, frame = self.ai_cap.read()
            if not ret:
                self._stop_ai_video()
                return

        # POS_FRAMES sau khi read() là chỉ số khung KẾ TIẾP -> khung vừa đọc là POS-1
        self.ai_frame_idx = max(0, int(self.ai_cap.get(cv2.CAP_PROP_POS_FRAMES)) - 1)
        self.slider_ai_time.setValue(self.ai_frame_idx)
        self._process_and_display_ai(frame)

    def _render_current_ai_frame(self):
        if not self.ai_cap or not self.ai_cap.isOpened():
            return
        self.ai_cap.set(cv2.CAP_PROP_POS_FRAMES, self.ai_frame_idx)
        ret, frame = self.ai_cap.read()
        if ret:
            self._process_and_display_ai(frame)

    def _process_and_display_ai(self, raw_frame: np.ndarray):
        cur_sec = self.ai_frame_idx / self.fps if self.fps > 0 else 0.0
        tot_sec = self.total_frames / self.fps if self.fps > 0 else 0.0
        self.lbl_ai_time.setText(f"{self._fmt_time(cur_sec)} / {self._fmt_time(tot_sec)}")

        # 1. CHẠY LÕI PHÂN TÍCH THỊ GIÁC MÁY TÍNH (Lật ngửa: 1.0s nghi vấn, 2.5s cảnh báo nguy cấp)
        out_frame, stats = self.detector.process_frame(
            raw_frame,
            frame_idx=self.ai_frame_idx,
            fps=self.fps,
            demo_quick_alert=False
        )

        # 2. HIỂN THỊ KHUNG HÌNH ĐÃ GẮN BOUNDING BOX
        self._show_frame(out_frame, self.lbl_output_screen, self.stack_output)

        # 3. CẬP NHẬT TRẠNG THÁI & HUY HIỆU
        total_ducks = stats.get("total_ducks", 0)
        norm_cnt = stats.get("normal_count", 0)
        alert_cnt = stats.get("alert_count", 0)
        suspect_cnt = stats.get("suspect_count", 0)

        self.current_ai_frame = out_frame
        self.last_stats = stats
        self._log_live_tracks(stats.get("tracks", []))

        # Chỉ ALERT (>= 2.5s) mới báo đỏ, phát âm báo, lưu bằng chứng và gợi ý hồ sơ thú y
        if alert_cnt:
            suspect_text = f"  •  Nghi vấn: {suspect_cnt} con" if suspect_cnt else ""
            self.lbl_output_badge.setText(f"CẢNH BÁO ĐỎ ({alert_cnt} VỊT LẬT NGỬA)")
            self.lbl_output_badge.setStyleSheet("""
                background-color: #FEE2E2;
                color: #B91C1C;
                border: 1px solid #FCA5A5;
                font-weight: 700;
                padding: 4px 12px;
                border-radius: 10px;
            """)
            self.lbl_output_footer.setText(
                f"Phát hiện {alert_cnt} cá thể lật ngửa nguy cấp!{suspect_text}  •  "
                f"Khỏe mạnh: {norm_cnt} con  •  Tổng theo dõi: {total_ducks}"
            )
            self.lbl_output_footer.setStyleSheet("color: #DC2626; font-weight: 700; font-size: 11px;")
            self.vet_suggest_btn.show()

            # Phát âm thanh cảnh báo (Beep ngắt quãng 2 giây/lần trong thread riêng)
            now = time.time()
            if self.sound_alert_enabled and (now - self.last_beep_time >= 2.0):
                self.last_beep_time = now
                threading.Thread(target=self._play_alert_sound, daemon=True).start()

            # Tự động lưu 1 ảnh bằng chứng khi phát hiện cảnh báo nguy cấp lần đầu
            if not self.auto_saved_first_alert:
                try:
                    ts = time.strftime("%Y%m%d_%H%M%S")
                    self._save_jpeg(self.evidence_dir / f"auto_alert_{ts}_frame_{self.ai_frame_idx:04d}.jpg", out_frame)
                    self.auto_saved_first_alert = True
                except Exception as e:
                    print(f"[AIMonitoringView WARNING] Không tự lưu được ảnh bằng chứng: {e}")
        elif suspect_cnt:
            self.lbl_output_badge.setText(f"NGHI VẤN ({suspect_cnt} VỊT CẦN THEO DÕI)")
            self.lbl_output_badge.setStyleSheet("""
                background-color: #FEF3C7;
                color: #92400E;
                border: 1px solid #FCD34D;
                font-weight: 700;
                padding: 4px 12px;
                border-radius: 10px;
            """)
            self.lbl_output_footer.setText(
                f"{suspect_cnt} cá thể nghi vấn, đang theo dõi thêm  •  "
                f"Khỏe mạnh: {norm_cnt} con  •  Tổng theo dõi: {total_ducks}"
            )
            self.lbl_output_footer.setStyleSheet("color: #B45309; font-weight: 700; font-size: 11px;")
        elif not total_ducks:
            self.lbl_output_badge.setText("KHÔNG PHÁT HIỆN VỊT")
            self.lbl_output_badge.setStyleSheet("""
                background-color: #F1F5F9;
                color: #64748B;
                border: 1px solid #E2E8F0;
                font-weight: 700;
                padding: 4px 12px;
                border-radius: 10px;
            """)
            self.lbl_output_footer.setText("Khung hình hiện tại không phát hiện được thân vịt nào")
            self.lbl_output_footer.setStyleSheet("color: #64748B; font-weight: 600; font-size: 11px;")
        else:
            self.lbl_output_badge.setText(f"ĐÀN VỊT KHỎE MẠNH ({total_ducks} CON)")
            self.lbl_output_badge.setStyleSheet("""
                background-color: #DCFCE7;
                color: #15803D;
                border: 1px solid #86EFAC;
                font-weight: 700;
                padding: 4px 12px;
                border-radius: 10px;
            """)
            self.lbl_output_footer.setText(
                f"Tất cả cá thể hoạt động bình thường  •  Tổng đàn quan sát: {total_ducks} con"
            )
            self.lbl_output_footer.setStyleSheet("color: #16A34A; font-weight: 600; font-size: 11px;")

        # 4. CẬP NHẬT BẢNG SỐ LIỆU ĐO ĐẠC REALTIME (HỖ TRỢ BỘ LỌC)
        self._render_tracks_table()

    def _render_tracks_table(self):
        """Hiển thị bảng số liệu theo thời gian thực kèm tính năng lọc cá thể bất thường."""
        tracks = self.last_stats.get("tracks", [])
        if hasattr(self, "chk_filter_abnormal") and self.chk_filter_abnormal.isChecked():
            display_tracks = [t for t in tracks if t.get("level") in ("ALERT", "SUSPECT")]
        else:
            display_tracks = tracks

        self.table_tracks.setRowCount(len(display_tracks))
        for row, tr in enumerate(display_tracks):
            # ID âm = phát hiện chưa được tracker cấp ID
            it_id = QTableWidgetItem(f"#{tr['track_id']}" if tr['track_id'] >= 0 else "#?")
            it_id.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_id.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))

            it_status = QTableWidgetItem(tr["status"])
            _why = describe_signals(tr.get("flip_reason"))
            it_status.setToolTip(f"Dấu hiệu hình học khung này: {_why}" if _why else "Chưa thấy dấu hiệu lật ngửa ở khung này")
            if tr["level"] == "ALERT":
                it_status.setForeground(QColor("#DC2626"))
                it_status.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            elif tr["level"] == "SUSPECT":
                it_status.setForeground(QColor("#D97706"))
                it_status.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            else:
                it_status.setForeground(QColor("#16A34A"))
                it_status.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))

            it_conf = QTableWidgetItem(f"{tr['conf']:.1%}")
            it_conf.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            it_inv = QTableWidgetItem(f"{tr['inv_sec']:.1f} s")
            it_inv.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if tr['inv_sec'] > 0:
                it_inv.setForeground(QColor("#DC2626" if tr["level"] == "ALERT" else "#D97706"))
                it_inv.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))

            it_span = QTableWidgetItem(f"{tr['span_ratio']:.2f} W")
            it_span.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            it_center = QTableWidgetItem(f"({tr['cx']}, {tr['cy']})")
            it_center.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            signals = describe_signals(tr.get("flip_reason"))
            it_signal = QTableWidgetItem(signals or "—")
            it_signal.setToolTip(signals or "Khung này không có tín hiệu lật")
            if signals:
                it_signal.setForeground(QColor("#B91C1C"))
            it_id.setData(Qt.ItemDataRole.UserRole, tr["track_id"])

            self.table_tracks.setItem(row, 0, it_id)
            self.table_tracks.setItem(row, 1, it_status)
            self.table_tracks.setItem(row, 2, it_signal)
            self.table_tracks.setItem(row, 3, it_conf)
            self.table_tracks.setItem(row, 4, it_inv)
            self.table_tracks.setItem(row, 5, it_span)
            self.table_tracks.setItem(row, 6, it_center)

    # ==================== PHÁT LẠI CLIP TỪ GIÁM SÁT TRỰC TIẾP ====================

    def _reset_detector(self) -> None:
        """Xóa tracker, bộ đếm thời gian và nhật ký khung (Track ID sẽ được cấp lại)."""
        self.detector.reset()
        self._live_log.clear()

    def _log_live_tracks(self, tracks: list[dict]) -> None:
        for tr in tracks:
            if tr["track_id"] >= 0:
                self._live_log.setdefault(tr["track_id"], {})[self.ai_frame_idx] = {
                    "f": self.ai_frame_idx, "box": tr["box"], "reason": tr["flip_reason"],
                    "orient": tr["orientation"], "legs": tr["legs"], "level": tr["level"],
                }

    def _build_live_clip(self, track_id: int):
        """Clip của một Track ID đang giám sát: đợt Cam/Đỏ nếu có, nếu không thì toàn bộ thời gian đã theo dõi."""
        log = self._live_log.get(track_id)
        if not log or not self._selected_video_path:
            return None
        frames = [dict(log[f]) for f in sorted(log)]
        risky = [e["f"] for e in frames if e["level"] in ("ALERT", "SUSPECT")]
        span = risky or [e["f"] for e in frames]
        clip = Clip(video_path=self._selected_video_path, track_id=track_id, frames=frames,
                    start_sec=span[0] / self.fps, end_sec=span[-1] / self.fps,
                    max_gap=max(2, int(self.fps * 0.5)))
        return mark_inside(clip, self.fps)

    def _replay_live_row(self, row: int) -> None:
        item = self.table_tracks.item(row, 0)
        if item is None:
            return
        clip = self._build_live_clip(item.data(Qt.ItemDataRole.UserRole))
        if clip is None:
            return
        if self.ai_is_playing:
            self._pause_ai_video()
        ClipReplayDialog(clip, self.current_user, parent=self).exec()

    def _play_alert_sound(self):
        """Phát âm thanh cảnh báo ngắn (Bíp Bíp) bằng winsound hoặc QApplication.beep."""
        if not self.sound_alert_enabled:
            return
        try:
            import winsound
            winsound.Beep(1400, 100)
            time.sleep(0.05)
            winsound.Beep(1800, 140)
        except Exception:
            try:
                QApplication.beep()
            except Exception:
                pass

    def _toggle_sound_alert(self):
        """Bật / Tắt âm thanh cảnh báo khẩn cấp."""
        self.sound_alert_enabled = not self.sound_alert_enabled
        if self.sound_alert_enabled:
            self.btn_sound_toggle.setText(" Âm báo: BẬT")
            self.btn_sound_toggle.setIcon(get_icon("fa5s.volume-up", color="#15803D"))
            self.btn_sound_toggle.setStyleSheet("""
                QPushButton {
                    background-color: #DCFCE7;
                    color: #15803D;
                    border: 1px solid #86EFAC;
                    font-size: 11px;
                    font-weight: 700;
                    padding: 4px 10px;
                    border-radius: 6px;
                }
                QPushButton:hover { background-color: #BBF7D0; }
            """)
        else:
            self.btn_sound_toggle.setText(" Âm báo: TẮT")
            self.btn_sound_toggle.setIcon(get_icon("fa5s.volume-mute", color="#64748B"))
            self.btn_sound_toggle.setStyleSheet("""
                QPushButton {
                    background-color: #F1F5F9;
                    color: #64748B;
                    border: 1px solid #CBD5E1;
                    font-size: 11px;
                    font-weight: 700;
                    padding: 4px 10px;
                    border-radius: 6px;
                }
                QPushButton:hover { background-color: #E2E8F0; }
            """)

    def _save_jpeg(self, path: Path, frame: np.ndarray):
        """Lưu ảnh JPEG; báo lỗi nếu thất bại (cv2.imwrite chỉ trả False, dễ báo "đã lưu" nhầm)."""
        ok, buf = cv2.imencode(".jpg", frame)
        if not ok:
            raise OSError("Không mã hóa được ảnh JPEG")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(buf.tobytes())

    def _export_evidence_snapshot(self):
        """Lưu khung hình hiện tại đang có bounding box AI vào thư mục bằng chứng."""
        if self.current_ai_frame is None:
            QMessageBox.warning(self, "Chưa có khung hình", "Vui lòng phân tích hoặc tạm dừng video để chụp ảnh bằng chứng!")
            return

        timestamp_str = time.strftime("%Y%m%d_%H%M%S")
        filename = f"evidence_{timestamp_str}_frame_{self.ai_frame_idx:04d}.jpg"
        save_path = self.evidence_dir / filename
        try:
            self._save_jpeg(save_path, self.current_ai_frame)
            msg = QMessageBox(self)
            msg.setIcon(QMessageBox.Icon.Information)
            msg.setWindowTitle("Đã lưu ảnh bằng chứng")
            msg.setText(f"Đã lưu thành công ảnh bằng chứng viền AI!\n\n📁 File: {filename}\n📁 Thư mục: {self.evidence_dir}")
            btn_open = msg.addButton("Mở thư mục ảnh", QMessageBox.ButtonRole.ActionRole)
            msg.addButton("Đóng", QMessageBox.ButtonRole.RejectRole)
            msg.exec()
            if msg.clickedButton() == btn_open:
                import os
                os.startfile(str(self.evidence_dir))
        except Exception as e:
            QMessageBox.critical(self, "Lỗi lưu ảnh", f"Không thể lưu file ảnh: {e}")

    def _fmt_time(self, seconds: float) -> str:
        m = int(seconds // 60)
        s = int(seconds % 60)
        return f"{m:02d}:{s:02d}"

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Chỉ co giãn lại khung đã có; chạy lại AI ở đây sẽ cộng dồn thời gian ngửa khi đang tạm dừng
        if self.current_input_frame is not None:
            self._show_frame(self.current_input_frame, self.lbl_input_screen, self.stack_input)
        if self.current_ai_frame is not None:
            self._show_frame(self.current_ai_frame, self.lbl_output_screen, self.stack_output)

    # =========================================================================
    # TAB 2: GIÁM SÁT NHIỀU CHUỒNG (MULTI-BARN SIMULATION)
    # =========================================================================

    def _build_multi_barn_tab(self) -> None:
        mb_layout = QVBoxLayout(self.multi_barn_tab)
        mb_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        mb_layout.addWidget(scroll)

        self.multi_barn_widget = MultiBarnSimulationWidget(self.current_user)
        scroll.setWidget(self.multi_barn_widget)

    # =========================================================================
    # TAB 3: LỊCH SỬ PHÂN TÍCH (HISTORY TAB)
    # =========================================================================

    def _build_history_tab(self) -> None:
        layout = QVBoxLayout(self.history_tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        hdr_card = QFrame()
        hdr_card.setObjectName("Card")
        hc_lay = QHBoxLayout(hdr_card)
        hc_lay.setContentsMargins(8, 6, 8, 6)
        hc_lay.setSpacing(8)

        hc_title = QLabel("<b>Lịch sử các phiên phân tích Video / Camera AI</b>")
        hc_title.setStyleSheet("font-size: 11px;")
        hc_lay.addWidget(hc_title)
        hc_lay.addStretch()

        replay_btn = QPushButton(" Xem lại video đã chọn")
        replay_btn.setIcon(get_icon("fa5s.play-circle", color="#FFFFFF"))
        replay_btn.setFixedHeight(28)
        replay_btn.setStyleSheet("font-size: 10px; font-weight: 700; background-color: #2E7D32;")
        replay_btn.clicked.connect(self._replay_selected_history)
        hc_lay.addWidget(replay_btn)

        track_btn = QPushButton(" Xem chi tiết cá thể")
        track_btn.setIcon(get_icon("fa5s.list-ul", color="#2E7D32"))
        track_btn.setObjectName("SecondaryButton")
        track_btn.setFixedHeight(28)
        track_btn.setStyleSheet("font-size: 10px; font-weight: 700;")
        track_btn.clicked.connect(self._view_selected_history_tracks)
        hc_lay.addWidget(track_btn)

        open_folder_btn = QPushButton(" Mở thư mục video (Explorer)")
        open_folder_btn.setIcon(get_icon("fa5s.folder-open", color="#2E7D32"))
        open_folder_btn.setObjectName("SecondaryButton")
        open_folder_btn.setFixedHeight(28)
        open_folder_btn.setStyleSheet("font-size: 10px;")
        open_folder_btn.clicked.connect(self._open_videos_folder)
        hc_lay.addWidget(open_folder_btn)

        pdf_btn = QPushButton(" Xuất phiếu PDF")
        pdf_btn.setIcon(get_icon("fa5s.file-pdf", color="#2E7D32"))
        pdf_btn.setObjectName("SecondaryButton")
        pdf_btn.setFixedHeight(28)
        pdf_btn.setStyleSheet("font-size: 10px; font-weight: 700;")
        pdf_btn.clicked.connect(self._export_selected_history_pdf)
        hc_lay.insertWidget(hc_lay.indexOf(open_folder_btn), pdf_btn)

        layout.addWidget(hdr_card)

        self.history_table = build_table(
            ["Tệp Video", "Thời lượng", "Độ phân giải", "FPS", "Thời gian phân tích", "Trạng thái", "Cảnh báo", "Phiên bản Model"]
        )
        self.history_table.itemDoubleClicked.connect(self._on_history_double_clicked)
        layout.addWidget(self.history_table)

        self.history_empty = EmptyState("Chưa có phiên phân tích nào trong lịch sử.")
        layout.addWidget(self.history_empty)

    def _export_selected_history_pdf(self) -> None:
        sess_id, _ = self._get_selected_history_session()
        if sess_id:
            self._export_session_pdf(sess_id)

    def _export_session_pdf(self, session_id) -> None:
        if not session_id:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            path = PdfReportService().export_ai_diagnosis(self.current_user.username, session_id)
        except (ValidationError, OSError) as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Không xuất được PDF", str(exc))
            return
        QApplication.restoreOverrideCursor()
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("Đã xuất phiếu chẩn đoán")
        box.setText(f"Đã lưu phiếu PDF:\n{path}")
        open_btn = box.addButton("Mở phiếu", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Đóng", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == open_btn:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _open_videos_folder(self) -> None:
        import os
        VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(VIDEOS_DIR))
        except Exception:
            QMessageBox.information(self, "Thư mục video", f"Thư mục lưu trữ video: {VIDEOS_DIR}")

    def _get_selected_history_session(self):
        row = self.history_table.currentRow()
        if row < 0:
            QMessageBox.warning(self, "Chưa chọn phiên", "Vui lòng nhấp chọn một dòng phiên phân tích trong bảng để xem lại.")
            return None, None
        item = self.history_table.item(row, 0)
        if not item:
            return None, None
        sess_id = item.data(Qt.ItemDataRole.UserRole)
        video_path = item.data(Qt.ItemDataRole.UserRole + 1)
        return sess_id, video_path

    def _on_history_double_clicked(self, item) -> None:
        self._replay_selected_history()

    def _replay_selected_history(self) -> None:
        sess_id, video_path = self._get_selected_history_session()
        if not sess_id or not video_path:
            return
        self.tabs.setCurrentIndex(0)
        if not Path(video_path).is_file():
            QMessageBox.warning(
                self, "Không còn tệp video",
                f"Phiên này không còn tệp video trên máy (có thể được tạo ở máy khác):\n{video_path}")
            return
        self._on_video_selected(video_path)

    def _view_selected_history_tracks(self) -> None:
        sess_id, _ = self._get_selected_history_session()
        if not sess_id:
            return
        dlg = TrackDetailDialog(session_id=sess_id, session_result=None, parent=self,
                                current_user=self.current_user)
        dlg.exec()

    def _refresh_history(self) -> None:
        sessions = self._service.list_sessions()
        alert_counts = self._service.alert_counts()
        self.history_table.setRowCount(len(sessions))
        for row, s in enumerate(sessions):
            set_row(self.history_table, row, [
                s.file_name, f"{s.duration:.1f}s" if s.duration else "-",
                s.resolution or "-", s.fps or "-",
                s.started_at.strftime("%Y-%m-%d %H:%M") if s.started_at else "-",
                AISessionStatus.LABELS_VI.get(s.status, s.status),
                alert_counts.get(s.id, 0), s.model_version,
            ])
            item = self.history_table.item(row, 0)
            if item:
                item.setData(Qt.ItemDataRole.UserRole, s.id)
                item.setData(Qt.ItemDataRole.UserRole + 1, s.video_path)
        fit_table_height(self.history_table)
        self.history_table.setVisible(bool(sessions))
        self.history_empty.setVisible(not sessions)

    # =========================================================================
    # TAB 4: MA TRẬN NHẦM LẪN (CONFUSION MATRIX)
    # =========================================================================

    def _build_matrix_tab(self) -> None:
        layout = QVBoxLayout(self.matrix_tab)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        # 1. KPI TỔNG HỢP TOÀN DIỆN
        metric_card = QFrame()
        metric_card.setObjectName("Card")
        mc_layout = QHBoxLayout(metric_card)
        mc_layout.setContentsMargins(12, 10, 12, 10)
        mc_layout.setSpacing(10)

        def make_kpi(title, value, sub, color):
            frame = QFrame()
            fl = QVBoxLayout(frame)
            fl.setContentsMargins(4, 4, 4, 4)
            fl.setSpacing(2)
            t_lbl = QLabel(f"<b>{title}</b>")
            t_lbl.setStyleSheet("font-size: 11px; color: #475569;")
            v_lbl = QLabel(value)
            v_lbl.setStyleSheet(f"font-size: 19px; font-weight: 800; color: {color};")
            s_lbl = QLabel(sub)
            s_lbl.setStyleSheet("font-size: 9px; color: #64748B;")
            fl.addWidget(t_lbl)
            fl.addWidget(v_lbl)
            fl.addWidget(s_lbl)
            return frame

        mc_layout.addWidget(make_kpi("Độ chính xác Object (mAP@0.50)", "75.2% ± 0.9%", "Benchmark 3 seeds (Kaggle T4)", "#15803D"), 1)
        mc_layout.addWidget(make_kpi("Độ nhạy bắt thân vịt (Recall)", "75.0% ± 1.8%", "130/173 hộp thân tập Test", "#0284C7"), 1)
        mc_layout.addWidget(make_kpi("Độ chuẩn xác chân (Precision)", "78.1% ± 6.1%", "Định vị chân dang cao", "#D97706"), 1)
        mc_layout.addWidget(make_kpi("Clip bất thường phát hiện được", "1 / 2", "Bỏ sót ca khó; mới thử 3 clip", "#DC2626"), 1)
        layout.addWidget(metric_card)

        # 2. KHU VỰC 2 MA TRẬN NHẦM LẪN SONG SONG
        middle_layout = QHBoxLayout()
        middle_layout.setSpacing(12)

        # --- MA TRẬN 1: MỨC ĐỐI TƯỢNG (YOLOv8n Object Detection - 252 nhãn Test Set) ---
        cm1_card = QFrame()
        cm1_card.setObjectName("Card")
        cm1_layout = QVBoxLayout(cm1_card)
        cm1_layout.setContentsMargins(12, 10, 12, 10)
        cm1_layout.setSpacing(8)

        cm1_hdr = QLabel("<b>1. Ma trận Nhầm lẫn: Nhận diện Đối tượng (YOLOv8n - 252 nhãn Test Set)</b>")
        cm1_hdr.setStyleSheet("font-size: 11px; color: #0F5132;")
        cm1_layout.addWidget(cm1_hdr)

        grid1 = QGridLayout()
        grid1.setSpacing(5)

        h_act1 = QLabel("<b>Thực tế \\ Dự đoán</b>")
        h_act1.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_act1.setStyleSheet("font-size: 10px; color: #475569; background: #F1F5F9; border-radius: 4px; padding: 4px;")
        grid1.addWidget(h_act1, 0, 0)

        h_p_chan = QLabel("<b>chan (Chân)</b>")
        h_p_chan.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_p_chan.setStyleSheet("font-size: 10px; font-weight: 700; color: #D97706; background: #FEF3C7; border-radius: 4px; padding: 4px;")
        grid1.addWidget(h_p_chan, 0, 1)

        h_p_than = QLabel("<b>than (Thân)</b>")
        h_p_than.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_p_than.setStyleSheet("font-size: 10px; font-weight: 700; color: #15803D; background: #DCFCE7; border-radius: 4px; padding: 4px;")
        grid1.addWidget(h_p_than, 0, 2)

        h_p_bg = QLabel("<b>Background (Miss)</b>")
        h_p_bg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_p_bg.setStyleSheet("font-size: 10px; color: #64748B; background: #F8FAFC; border-radius: 4px; padding: 4px;")
        grid1.addWidget(h_p_bg, 0, 3)

        lbl_a_chan = QLabel("<b>chan (79)</b>")
        lbl_a_chan.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_a_chan.setStyleSheet("font-size: 10px; background: #FEF3C7; border-radius: 4px; padding: 4px;")
        grid1.addWidget(lbl_a_chan, 1, 0)

        c_chan_chan = QLabel("<b style='color:#92400E; font-size:13px;'>54</b><br><span style='font-size:9px;'>TP chan (68.7%)</span>")
        c_chan_chan.setAlignment(Qt.AlignmentFlag.AlignCenter)
        c_chan_chan.setStyleSheet("background: #FDE68A; border: 1.5px solid #D97706; border-radius: 4px; padding: 3px;")
        grid1.addWidget(c_chan_chan, 1, 1)

        c_chan_than = QLabel("<span style='color:#64748B;'>1</span>")
        c_chan_than.setAlignment(Qt.AlignmentFlag.AlignCenter)
        c_chan_than.setStyleSheet("background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 4px;")
        grid1.addWidget(c_chan_than, 1, 2)

        c_chan_bg = QLabel("<b style='color:#DC2626;'>24</b><br><span style='font-size:9px;'>FN chan</span>")
        c_chan_bg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        c_chan_bg.setStyleSheet("background: #FEE2E2; border: 1px solid #FCA5A5; border-radius: 4px; padding: 3px;")
        grid1.addWidget(c_chan_bg, 1, 3)

        lbl_a_than = QLabel("<b>than (173)</b>")
        lbl_a_than.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_a_than.setStyleSheet("font-size: 10px; background: #DCFCE7; border-radius: 4px; padding: 4px;")
        grid1.addWidget(lbl_a_than, 2, 0)

        c_than_chan = QLabel("<span style='color:#64748B;'>2</span>")
        c_than_chan.setAlignment(Qt.AlignmentFlag.AlignCenter)
        c_than_chan.setStyleSheet("background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 4px;")
        grid1.addWidget(c_than_chan, 2, 1)

        c_than_than = QLabel("<b style='color:#166534; font-size:13px;'>130</b><br><span style='font-size:9px;'>TP than (75.0%)</span>")
        c_than_than.setAlignment(Qt.AlignmentFlag.AlignCenter)
        c_than_than.setStyleSheet("background: #BBF7D0; border: 1.5px solid #16A34A; border-radius: 4px; padding: 3px;")
        grid1.addWidget(c_than_than, 2, 2)

        c_than_bg = QLabel("<b style='color:#DC2626;'>41</b><br><span style='font-size:9px;'>FN than</span>")
        c_than_bg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        c_than_bg.setStyleSheet("background: #FEE2E2; border: 1px solid #FCA5A5; border-radius: 4px; padding: 3px;")
        grid1.addWidget(c_than_bg, 2, 3)

        cm1_layout.addLayout(grid1)

        sub1 = QLabel("<i>*Ghi chú: Lớp thân đạt mAP50=77.5%, lớp chân mAP50=72.8% do kích thước nhỏ, mảnh trên nền chuồng lưới.</i>")
        sub1.setWordWrap(True)
        sub1.setStyleSheet("font-size: 10px; color: #64748B;")
        cm1_layout.addWidget(sub1)
        middle_layout.addWidget(cm1_card, 1)

        # --- MA TRẬN 2: MỨC HÀNH VI / VIDEO (Behavior Detection - Kiểm thử Video thực tế) ---
        cm2_card = QFrame()
        cm2_card.setObjectName("Card")
        cm2_layout = QVBoxLayout(cm2_card)
        cm2_layout.setContentsMargins(12, 10, 12, 10)
        cm2_layout.setSpacing(8)

        cm2_hdr = QLabel("<b>2. Ma trận Nhầm lẫn: Phát hiện Bất thường (Mức Video, giám sát trực tiếp - 3 clip thực tế)</b>")
        cm2_hdr.setStyleSheet("font-size: 11px; color: #0F5132;")
        cm2_layout.addWidget(cm2_hdr)

        grid2 = QGridLayout()
        grid2.setSpacing(5)

        h_act2 = QLabel("<b>Thực tế \\ Dự đoán</b>")
        h_act2.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_act2.setStyleSheet("font-size: 10px; color: #475569; background: #F1F5F9; border-radius: 4px; padding: 4px;")
        grid2.addWidget(h_act2, 0, 0)

        h_p_norm = QLabel("<b>Dự đoán: Bình thường</b>")
        h_p_norm.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_p_norm.setStyleSheet("font-size: 10px; font-weight: 700; color: #166534; background: #DCFCE7; border-radius: 4px; padding: 4px;")
        grid2.addWidget(h_p_norm, 0, 1)

        h_p_abn = QLabel("<b>Dự đoán: Lật ngửa (Bệnh)</b>")
        h_p_abn.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_p_abn.setStyleSheet("font-size: 10px; font-weight: 700; color: #991B1B; background: #FEE2E2; border-radius: 4px; padding: 4px;")
        grid2.addWidget(h_p_abn, 0, 2)

        lbl_a_norm = QLabel("<b>Thực tế:<br>Bình thường (1)</b>")
        lbl_a_norm.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_a_norm.setStyleSheet("font-size: 10px; background: #DCFCE7; border-radius: 4px; padding: 4px;")
        grid2.addWidget(lbl_a_norm, 1, 0)

        # TN
        tn_cell = QFrame()
        tn_cell.setStyleSheet("background-color: #DCFCE7; border: 1.5px solid #16A34A; border-radius: 4px; padding: 4px;")
        tn_lay = QVBoxLayout(tn_cell)
        tn_lay.setContentsMargins(2, 2, 2, 2)
        tn_lay.setSpacing(1)
        tn_lay.addWidget(QLabel("<b style='color:#166534; font-size:13px;'>TN = 1 video</b>"))
        tn_lay.addWidget(QLabel("<span style='font-size:9px; color:#15803D;'>Clip bình thường, 75 giây</span>"))
        grid2.addWidget(tn_cell, 1, 1)

        # FP
        fp_cell = QFrame()
        fp_cell.setStyleSheet("background-color: #FEF3C7; border: 1px solid #FCD34D; border-radius: 4px; padding: 4px;")
        fp_lay = QVBoxLayout(fp_cell)
        fp_lay.setContentsMargins(2, 2, 2, 2)
        fp_lay.setSpacing(1)
        fp_lay.addWidget(QLabel("<b style='color:#92400E; font-size:13px;'>FP = 0 video</b>"))
        fp_lay.addWidget(QLabel("<span style='font-size:9px; color:#B45309;'>Lưu phiên 5 FPS: 1 đợt giả</span>"))
        grid2.addWidget(fp_cell, 1, 2)

        lbl_a_abn = QLabel("<b>Thực tế:<br>Bất thường (2)</b>")
        lbl_a_abn.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_a_abn.setStyleSheet("font-size: 10px; background: #FEE2E2; border-radius: 4px; padding: 4px;")
        grid2.addWidget(lbl_a_abn, 2, 0)

        # FN
        fn_cell = QFrame()
        fn_cell.setStyleSheet("background-color: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 4px; padding: 4px;")
        fn_lay = QVBoxLayout(fn_cell)
        fn_lay.setContentsMargins(2, 2, 2, 2)
        fn_lay.setSpacing(1)
        fn_lay.addWidget(QLabel("<b style='color:#64748B; font-size:13px;'>FN = 1 video</b>"))
        fn_lay.addWidget(QLabel("<span style='font-size:9px; color:#64748B;'>Ca khó: ngoẹo cổ, lăn người</span>"))
        grid2.addWidget(fn_cell, 2, 1)

        # TP
        tp_cell = QFrame()
        tp_cell.setStyleSheet("background-color: #FEE2E2; border: 2px solid #DC2626; border-radius: 4px; padding: 4px;")
        tp_lay = QVBoxLayout(tp_cell)
        tp_lay.setContentsMargins(2, 2, 2, 2)
        tp_lay.setSpacing(1)
        tp_lay.addWidget(QLabel("<b style='color:#991B1B; font-size:13px;'>TP = 1 video</b>"))
        tp_lay.addWidget(QLabel("<span style='font-size:9px; color:#B91C1C;'>Clip vịt con nằm ngửa, dang chân</span>"))
        grid2.addWidget(tp_cell, 2, 2)

        cm2_layout.addLayout(grid2)

        sub2 = QLabel("<i>*Ghi chú: Nhãn đúng/sai xác định bằng quan sát video; 3 clip chưa đủ để kết luận độ chính xác tổng quát.</i>")
        sub2.setWordWrap(True)
        sub2.setStyleSheet("font-size: 10px; color: #64748B;")
        cm2_layout.addWidget(sub2)
        middle_layout.addWidget(cm2_card, 1)

        layout.addLayout(middle_layout)

        # 3. BẢNG BÁO CÁO PHÂN LOẠI CHI TIẾT (CLASSIFICATION REPORT)
        table_card = QFrame()
        table_card.setObjectName("Card")
        tc_lay = QVBoxLayout(table_card)
        tc_lay.setContentsMargins(12, 10, 12, 10)
        tc_lay.setSpacing(6)

        tc_lay.addWidget(QLabel("<b>3. Bảng Báo cáo Đánh giá Định lượng Mô hình & Pipeline (Classification Report)</b>"))

        self.matrix_table = build_table([
            "Hạng mục đánh giá",
            "Tập dữ liệu kiểm thử",
            "Precision (P)",
            "Recall (R)",
            "mAP@0.50 / F1",
            "Độ trễ xử lý (Latency)",
            "Đánh giá Nghiệm thu Đề tài"
        ])
        self.matrix_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        report_rows = [
            ["YOLOv8n: Lớp than (Thân vịt)", "Test Set (173 nhãn)", "74.5% ± 4.7%", "75.0% ± 1.8%", "mAP50 = 77.5% ± 3.0%", "4.7 ms / frame", "Đạt yêu cầu nhận diện thân vịt"],
            ["YOLOv8n: Lớp chan (Chân vịt)", "Test Set (79 nhãn)", "78.1% ± 6.1%", "68.7% ± 5.0%", "mAP50 = 72.8% ± 1.4%", "4.7 ms / frame", "Đạt chuẩn định vị chân dang cao"],
            ["YOLOv8n: Trung bình toàn mô hình", "Test Set (252 nhãn)", "76.3% ± 4.2%", "71.8% ± 3.3%", "mAP50 = 75.2% ± 0.9%", "10.3 ms (YOLO, GPU T4)", "Trung bình ± độ lệch chuẩn của 3 seed"],
            ["Pipeline: Phát hiện Vịt Lật Ngửa", "3 clip: bình thường, bất thường, ca khó", "Báo giả: trực tiếp 0, lưu phiên 1", "Phát hiện 1/2 clip bất thường", "Chưa tính (thiếu nhãn khung)", "5.8 - 12.4 FPS (CPU i5)", "Còn bỏ sót ca khó; mẫu rất nhỏ"],
        ]
        self.matrix_table.setRowCount(len(report_rows))
        for r_idx, r_data in enumerate(report_rows):
            set_row(self.matrix_table, r_idx, r_data)
        fit_table_height(self.matrix_table, max_rows=5)
        tc_lay.addWidget(self.matrix_table)

        layout.addWidget(table_card)

    # =========================================================================
    # DIALOG ACTIONS & REFRESH
    # =========================================================================

    def _open_track_detail_dialog(self) -> None:
        session_id = getattr(self, "_last_session_id", None)
        dlg = TrackDetailDialog(
            session_id=session_id,
            session_result=getattr(self, "_current_session_result", None),
            parent=self,
            current_user=self.current_user,
        )
        dlg.exec()

    def _open_veterinary_form(self) -> None:
        from app.ui.veterinary.veterinary_record_dialog import VeterinaryRecordDialog
        from app.config.constants import Roles
        draft = self._service.find_vet_draft(self._last_session_id) if self._last_session_id else None
        if self.current_user.role_name == Roles.STAFF:
            QMessageBox.information(
                self, "Bệnh án thú y",
                "Bệnh án do bác sĩ thú y phụ trách. Hãy báo bác sĩ kiểm tra cảnh báo này.")
            return
        if draft is not None:
            VeterinaryRecordDialog(self.current_user, record=draft, parent=self).exec()
            return
        dlg = VeterinaryRecordDialog(self.current_user, parent=self)
        flock_id = self.flock_combo.currentData()
        if flock_id:
            idx = dlg.flock_combo.findData(flock_id)
            if idx >= 0:
                dlg.flock_combo.setCurrentIndex(idx)
        if self._selected_video_path:
            dlg.symptoms_input.setPlainText(
                f"Phát hiện cảnh báo AI từ video {Path(self._selected_video_path).name}: "
                f"Cá thể có biểu hiện hành vi bất thường (té ngã, lật ngửa bụng lên trời kéo dài)."
            )
            dlg.diagnosis_input.setPlainText("Hành vi bất thường: Bệnh Lật Ngửa / Té ngã / Co giật (AI)")
            dlg.treatment_input.setPlainText("Cách ly theo dõi cá thể có hành vi bất thường, bổ sung điện giải và kiểm tra sức khỏe đàn.")
            if self.current_user.role_name == Roles.VETERINARIAN:
                dlg.set_veterinarian(self.current_user.full_name or self.current_user.username)
        if dlg.exec():
            QMessageBox.information(
                self,
                "Tạo Hồ sơ Bệnh án",
                "Đã lưu Hồ sơ Bệnh án Thú y thành công! Bạn có thể xem chi tiết tại danh mục 'Hồ sơ bệnh án'."
            )

    def _populate_flock_barn_combos(self) -> None:
        from app.services.flock_service import FlockService
        from app.services.barn_service import BarnService

        curr_flock = self.flock_combo.currentData()
        curr_barn = self.barn_combo.currentData()

        self.flock_combo.clear()
        self.barn_combo.clear()

        self.flock_combo.addItem("-- Tự động chọn Đàn vịt --", None)
        self.barn_combo.addItem("-- Tự động chọn Chuồng --", None)

        try:
            flocks = FlockService().list_flocks()
            for f in flocks:
                code_str = f" ({f.flock_code})" if getattr(f, "flock_code", None) else ""
                self.flock_combo.addItem(f"{f.name}{code_str}", f.id)
        except Exception:
            pass

        try:
            barns = BarnService().list_barns()
            for b in barns:
                code_str = f" ({b.code})" if getattr(b, "code", None) else ""
                self.barn_combo.addItem(f"{b.name}{code_str}", b.id)
        except Exception:
            pass

        if curr_flock is not None:
            idx = self.flock_combo.findData(curr_flock)
            if idx >= 0:
                self.flock_combo.setCurrentIndex(idx)
        if curr_barn is not None:
            idx = self.barn_combo.findData(curr_barn)
            if idx >= 0:
                self.barn_combo.setCurrentIndex(idx)

    def refresh(self) -> None:
        self.detector.conf_thresh = SettingsService().load()["ai_confidence"]
        self._populate_flock_barn_combos()
        self._refresh_history()

    def closeEvent(self, event):
        self.multi_barn_widget.stop()
        self._stop_input_video()
        self._stop_ai_video()
        if self.input_cap:
            self.input_cap.release()
        if self.ai_cap:
            self.ai_cap.release()
        super().closeEvent(event)
