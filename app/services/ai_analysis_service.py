"""
AI Analysis Service - Business logic & Database Seam for AI pipeline results.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import func

from app.database.connection import session_scope
from app.database.models import (
    AIAnalysisSession, AIDetectionResult, AIAlert, Notification, Flock, VeterinaryRecord, Disease
)
from app.repositories.ai_repository import AISessionRepository, AIDetectionRepository, AIAlertRepository
from app.ai.ai_service import get_ai_service, AIAnalysisResult
from app.ai.video_processor import extract_metadata, VideoMetadata
from app.services.settings_service import SettingsService
from app.services.evidence_service import frame_at
from app.services.clip_service import save_clips
from app.utils.logger import log_action, get_logger
from app.config.constants import AlertStatus, AlertSeverity, AlertType, VetRecordStatus, AISessionStatus

logger = get_logger("ai_analysis_service")


class AIAnalysisService:
    def __init__(self) -> None:
        self._session_repo = AISessionRepository()
        self._detection_repo = AIDetectionRepository()
        self._alert_repo = AIAlertRepository()
        self._ai_service = get_ai_service()

    def get_video_metadata(self, video_path: str) -> VideoMetadata:
        return extract_metadata(video_path)

    def run_analysis(self, actor: str, video_path: str, metadata: VideoMetadata, flock_id: int | None = None, barn_id: int | None = None) -> AIAnalysisSession:
        """
        Executes AI analysis pipeline and runs the fully automated end-to-end workflow:
        1. Saves AI Analysis Session metadata.
        2. Persists AI Detections & Bounding Box Coordinates.
        3. Creates System Alerts & Unread Notifications.
        4. Links AI alerts directly to Veterinary Medical Records (VeterinaryRecord).
        """
        result: AIAnalysisResult = self._ai_service.analyze_video(video_path)
        settings = SettingsService().load()

        import time

        max_retries = 5
        ai_session = None

        for attempt in range(max_retries):
            try:
                with session_scope() as session:
                    ai_session = AIAnalysisSession(
                        video_path=video_path,
                        file_name=metadata.file_name,
                        duration=metadata.duration_seconds,
                        resolution=metadata.resolution,
                        fps=metadata.fps,
                        completed_at=dt.datetime.now(),
                        status=result.status,
                        model_version=result.model_version,
                        notes=result.message,
                        flock_id=flock_id,
                        barn_id=barn_id or self._barn_of_flock(session, flock_id),
                    )
                    self._session_repo.add(session, ai_session)

                    has_sick_duck = False
                    sick_details = []

                    for det in result.detections:
                        is_sick = (
                            det.health_status in ("Có bệnh", "Bất thường")
                            or "bệnh" in str(det.behavior_label).lower()
                        )
                        if is_sick:
                            has_sick_duck = True
                            sick_details.append(f"Cá thể ID:{det.track_id} - {det.behavior_label}")

                        self._detection_repo.add(session, AIDetectionResult(
                            session_id=ai_session.id,
                            track_id=det.track_id,
                            timestamp=det.timestamp,
                            bbox_x=det.bbox[0] if det.bbox else None,
                            bbox_y=det.bbox[1] if det.bbox else None,
                            bbox_width=det.bbox[2] if det.bbox else None,
                            bbox_height=det.bbox[3] if det.bbox else None,
                            confidence=det.confidence,
                            behavior_label=det.behavior_label,
                            health_status=det.health_status,
                            notes=det.notes,
                        ))

                    for alert in result.alerts:
                        self._alert_repo.add(session, AIAlert(
                            session_id=ai_session.id,
                            track_id=alert.track_id,
                            alert_type=alert.alert_type,
                            severity=alert.severity,
                            timestamp=alert.timestamp,
                            description=alert.description,
                        ))

                    session.flush()  # ai_session.id is populated

                    abnormal = has_sick_duck or bool(result.alerts)
                    if abnormal and flock_id and settings["ai_auto_vet_draft"]:
                        self._create_vet_draft(session, ai_session, flock_id, metadata.file_name, result)

                    # Create Alert Notification
                    if result.status == AISessionStatus.FAILED:
                        session.add(Notification(
                            alert_type=AlertType.VIDEO_ANALYSIS_DONE,
                            severity=AlertSeverity.ORANGE,
                            title="Phân tích video thất bại",
                            message=f"Không phân tích được '{metadata.file_name}'. {result.message}"[:500],
                            reference_type="ai_session",
                            reference_id=ai_session.id,
                            status=AlertStatus.UNREAD,
                        ))
                    elif abnormal and not settings["ai_auto_alert"]:
                        pass  # người dùng tắt cảnh báo tự động trong Cài đặt
                    elif abnormal:
                        summary_str = "; ".join(sick_details[:2]) if sick_details else "Phát hiện triệu chứng té ngã / giảm vận động."
                        session.add(Notification(
                            alert_type=AlertType.AI_ABNORMAL_BEHAVIOR,
                            severity=AlertSeverity.RED,
                            title="CẢNH BÁO AI: Phát hiện vịt có dấu hiệu bệnh",
                            message=f"Hệ thống AI vừa phát hiện cá thể bất thường trong video '{metadata.file_name}'. Chi tiết: {summary_str}",
                            reference_type="ai_session",
                            reference_id=ai_session.id,
                            status=AlertStatus.UNREAD,
                        ))
                    else:
                        session.add(Notification(
                            alert_type=AlertType.VIDEO_ANALYSIS_DONE,
                            severity=AlertSeverity.GREEN,
                            title="Phân tích video hoàn thành",
                            message=f"Đã phân tích xong video '{metadata.file_name}'. Đàn vịt khỏe mạnh bình thường.",
                            reference_type="ai_session",
                            reference_id=ai_session.id,
                            status=AlertStatus.UNREAD,
                        ))

                    session.flush()
                    session.expunge(ai_session)
                break
            except Exception as exc:
                if "locked" in str(exc).lower() and attempt < max_retries - 1:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise

        if result.clips:
            try:
                save_clips(ai_session.id, video_path, result.fps or metadata.fps or 25.0, result.clips)
            except OSError as exc:  # thiếu quỹ đạo chỉ làm clip kém chi tiết, phiên vẫn hợp lệ
                logger.warning("Không lưu được dữ liệu phát lại clip phiên %s: %s", ai_session.id, exc)

        log_action(actor, "AI_ANALYZE_VIDEO", metadata.file_name)
        return ai_session

    @staticmethod
    def _barn_of_flock(session, flock_id: int | None) -> int | None:
        flock = session.get(Flock, flock_id) if flock_id else None
        return flock.barn_id if flock else None

    @staticmethod
    def _create_vet_draft(session, ai_session, flock_id: int, file_name: str, result) -> None:
        """Mở bệnh án NHÁP (trạng thái Theo dõi) để bác sĩ thú y xác nhận kết quả AI."""
        if session.get(Flock, flock_id) is None:
            return
        disease = session.query(Disease).filter(Disease.name == "Lật ngửa").first()
        first = min((a.timestamp or 0.0 for a in result.alerts), default=0.0)
        session.add(VeterinaryRecord(
            flock_id=flock_id,
            disease_id=disease.id if disease else None,
            diagnosis_date=dt.date.today(),
            animal_reference=f"Phiên AI #{ai_session.id}",
            symptoms=(
                f"AI phát hiện {len({a.track_id for a in result.alerts})} cá thể nghi lật ngửa "
                f"trong video {file_name} (từ giây {first:.1f})."
            )[:500],
            diagnosis="Nghi vấn lật ngửa (chờ bác sĩ thú y xác nhận)",
            treatment="Cách ly theo dõi cá thể nghi vấn, kiểm tra trực tiếp.",
            veterinarian="Chờ phân công",
            status=VetRecordStatus.THEO_DOI,
            source="AI_ANALYSIS",
        ))

    def find_vet_draft(self, session_id: int) -> VeterinaryRecord | None:
        with session_scope() as session:
            record = session.query(VeterinaryRecord).filter(
                VeterinaryRecord.source == "AI_ANALYSIS",
                VeterinaryRecord.animal_reference == f"Phiên AI #{session_id}",
            ).first()
            if record:
                session.expunge(record)
            return record

    def list_sessions_for_flock(self, flock_id: int) -> list[AIAnalysisSession]:
        with session_scope() as session:
            sessions = [s for s in self._session_repo.get_all(session) if s.flock_id == flock_id]
            session.expunge_all()
            return sessions

    def evidence_frame(self, session_id: int):
        """Khung hình ứng với cảnh báo đầu tiên của phiên (None nếu không có cảnh báo hoặc mất video)."""
        with session_scope() as session:
            ai_session = session.get(AIAnalysisSession, session_id)
            if ai_session is None or not ai_session.alerts:
                return None
            path = ai_session.video_path
            second = min((a.timestamp or 0.0) for a in ai_session.alerts)
        return frame_at(path, second + 0.5)

    def daily_stats(self, days: int = 14) -> list[tuple[dt.date, int, int]]:
        """(ngày, số phiên, số cảnh báo) cho ``days`` ngày gần nhất tính tới phiên mới nhất."""
        with session_scope() as session:
            sessions = [
                (s.started_at.date(), len(s.alerts))
                for s in self._session_repo.get_all(session) if s.started_at
            ]
        if not sessions:
            return []
        last = max(day for day, _ in sessions)
        result = []
        for offset in range(days - 1, -1, -1):
            day = last - dt.timedelta(days=offset)
            counts = [n for d, n in sessions if d == day]
            result.append((day, len(counts), sum(counts)))
        return result

    def list_sessions(self) -> list[AIAnalysisSession]:
        with session_scope() as session:
            sessions = self._session_repo.get_all(session)
            session.expunge_all()
            return sessions

    def get_session(self, session_id: int) -> AIAnalysisSession | None:
        with session_scope() as session:
            record = session.get(AIAnalysisSession, session_id)
            if record:
                session.expunge(record)
            return record

    def alert_counts(self) -> dict[int, int]:
        with session_scope() as session:
            rows = session.query(AIAlert.session_id, func.count(AIAlert.id)).group_by(AIAlert.session_id).all()
            return {session_id: count for session_id, count in rows}

    def get_session_alerts(self, session_id: int) -> list[AIAlert]:
        with session_scope() as session:
            alerts = self._alert_repo.get_for_session(session, session_id)
            session.expunge_all()
            return alerts
