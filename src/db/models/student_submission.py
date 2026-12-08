import uuid
from datetime import datetime
from typing import Any, Optional, TYPE_CHECKING
from sqlalchemy import String, Integer, Text, DateTime, ForeignKey, JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db.models.base import Base

if TYPE_CHECKING:
    from src.db.models.user import User

class StudentSubmission(Base):
    __tablename__ = "student_submissions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    paper_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    student_name: Mapped[str] = mapped_column(String(100), nullable=False)
    candidate_number: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    total_marks_awarded: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_marks_available: Mapped[int] = mapped_column(Integer, default=75, nullable=False)
    percentage: Mapped[str] = mapped_column(String(20), default="0%", nullable=False)
    grade: Mapped[str] = mapped_column(String(10), default="U", nullable=False)
    report_data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    teacher_feedback: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    teacher_score_override: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    user: Mapped[Optional["User"]] = relationship("User", back_populates="submissions")
