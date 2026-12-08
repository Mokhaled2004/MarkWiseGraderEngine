import uuid
from datetime import datetime
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, DateTime, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db.models.base import Base

if TYPE_CHECKING:
    from src.db.models.user import User
    from src.db.models.teacher_cohort import TeacherCohort

class TeacherStudentLink(Base):
    __tablename__ = "teacher_student_links"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    cohort_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("teacher_cohorts.id", ondelete="SET NULL"), index=True, nullable=True)
    teacher_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    student_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    class_label: Mapped[str] = mapped_column(String(100), default="General Cohort", nullable=False)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    cohort: Mapped[Optional["TeacherCohort"]] = relationship("TeacherCohort", back_populates="student_links")
    teacher: Mapped["User"] = relationship("User", foreign_keys=[teacher_id], back_populates="students_mapped")
    student: Mapped["User"] = relationship("User", foreign_keys=[student_id], back_populates="teachers_mapped")

    __table_args__ = (
        Index("ix_cohort_student_unique", "cohort_id", "student_id", unique=True),
    )
