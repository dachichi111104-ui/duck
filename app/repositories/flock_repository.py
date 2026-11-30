from __future__ import annotations

import datetime as dt

from sqlalchemy import select, func
from sqlalchemy.orm import Session, joinedload, selectinload

from app.database.models import Flock, FlockEvent, ProductionRecord, VeterinaryRecord
from app.repositories.base_repository import BaseRepository
from app.config.constants import FlockStatus


class FlockRepository(BaseRepository[Flock]):
    model = Flock

    def get_all(self, session: Session) -> list[Flock]:
        stmt = select(Flock).options(joinedload(Flock.barn)).order_by(Flock.flock_code)
        return list(session.execute(stmt).unique().scalars().all())

    def get_by_code(self, session: Session, code: str) -> Flock | None:
        return session.execute(select(Flock).where(Flock.flock_code == code)).scalar_one_or_none()

    def get_with_details(self, session: Session, flock_id: int) -> Flock | None:
        stmt = (
            select(Flock)
            .options(
                joinedload(Flock.barn),
                selectinload(Flock.events),
                selectinload(Flock.production_records),
                selectinload(Flock.veterinary_records).joinedload(VeterinaryRecord.disease),
                selectinload(Flock.vaccinations),
            )
            .where(Flock.id == flock_id)
        )
        return session.execute(stmt).unique().scalar_one_or_none()


    def get_active(self, session: Session) -> list[Flock]:
        return [
            f for f in self.get_all(session)
            if str(f.status or "").upper() not in (FlockStatus.COMPLETED, FlockStatus.CANCELLED)
        ]


class FlockEventRepository(BaseRepository[FlockEvent]):
    model = FlockEvent

    def get_for_flock(self, session: Session, flock_id: int) -> list[FlockEvent]:
        stmt = select(FlockEvent).where(FlockEvent.flock_id == flock_id).order_by(FlockEvent.event_date.desc())
        return list(session.execute(stmt).scalars().all())


class ProductionRecordRepository(BaseRepository[ProductionRecord]):
    model = ProductionRecord

    def get_for_flock(self, session: Session, flock_id: int) -> list[ProductionRecord]:
        stmt = (
            select(ProductionRecord)
            .options(joinedload(ProductionRecord.flock))
            .where(ProductionRecord.flock_id == flock_id)
            .order_by(ProductionRecord.record_date)
        )
        return list(session.execute(stmt).unique().scalars().all())

    def latest_date(self, session: Session) -> dt.date | None:
        return session.execute(select(func.max(ProductionRecord.record_date))).scalar()

    def get_since(self, session: Session, since: dt.date) -> list[ProductionRecord]:
        stmt = (
            select(ProductionRecord)
            .options(joinedload(ProductionRecord.flock))
            .where(ProductionRecord.record_date >= since)
            .order_by(ProductionRecord.record_date)
        )
        return list(session.execute(stmt).unique().scalars().all())
