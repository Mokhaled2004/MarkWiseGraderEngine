import uuid
from datetime import datetime
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Integer, Text, DateTime, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db.models.base import Base

if TYPE_CHECKING:
    from src.db.models.question import Question

class ExamPaper(Base):
    __tablename__ = "exam_papers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    board: Mapped[str] = mapped_column(String(50), default="Cambridge", nullable=False)
    qualification: Mapped[str] = mapped_column(String(50), default="IGCSE", nullable=False)
    subject_code: Mapped[str] = mapped_column(String(10), nullable=False)   # e.g. "YMA01"
    unit_code: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # e.g. "WST01", "WMA13", "WMA14"
    subject_title: Mapped[str] = mapped_column(String(100), default="Mathematics", nullable=False)
    paper_number: Mapped[int] = mapped_column(Integer, nullable=False)      # e.g. 4
    session: Mapped[str] = mapped_column(String(10), nullable=False)        # e.g. "s23"
    variant: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)              # e.g. 2023
    total_marks: Mapped[int] = mapped_column(Integer, nullable=False)       # e.g. 100
    duration_minutes: Mapped[int] = mapped_column(Integer, default=90)

    qp_filename: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    ms_filename: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="DRAFT", nullable=False) # DRAFT, VALIDATED, NEEDS_REVIEW
    validation_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    questions: Mapped[list["Question"]] = relationship(
        "Question",
        back_populates="paper",
        cascade="all, delete-orphan",
        order_by="Question.number"
    )

    __table_args__ = (
        Index("ix_papers_lookup", "subject_code", "year", "session", "paper_number", "variant", unique=True),
    )
