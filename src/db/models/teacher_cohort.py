import uuid
from datetime import datetime
from typing import TYPE_CHECKING
from sqlalchemy import String, Boolean, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db.models.base import Base

if TYPE_CHECKING:
    from src.db.models.user import User
    from src.db.models.teacher_student_link import TeacherStudentLink

class TeacherCohort(Base):
    __tablename__ = "teacher_cohorts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    teacher_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    session_term: Mapped[str] = mapped_column(String(50), nullable=False)  # e.g. "June 2026", "October 2025"
    subject_code: Mapped[str] = mapped_column(String(20), default="WST01", nullable=False)
    class_code: Mapped[str] = mapped_column(String(30), unique=True, index=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    teacher: Mapped["User"] = relationship("User", back_populates="cohorts")
    student_links: Mapped[list["TeacherStudentLink"]] = relationship("TeacherStudentLink", back_populates="cohort", cascade="all, delete-orphan")
