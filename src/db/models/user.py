import uuid
from datetime import datetime
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Integer, DateTime
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db.models.base import Base

if TYPE_CHECKING:
    from src.db.models.refresh_token import RefreshToken
    from src.db.models.student_submission import StudentSubmission
    from src.db.models.teacher_cohort import TeacherCohort
    from src.db.models.teacher_student_link import TeacherStudentLink

class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    email: Mapped[Optional[str]] = mapped_column(String(255), unique=True, index=True, nullable=True)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    hashed_password: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    auth_provider: Mapped[str] = mapped_column(String(30), default="email", nullable=False)  # 'email' or 'google'
    avatar_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    role: Mapped[str] = mapped_column(String(20), default="student", nullable=False)  # 'student', 'teacher', 'parent', 'admin'
    teacher_code: Mapped[Optional[str]] = mapped_column(String(20), unique=True, index=True, nullable=True)
    class_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    phone_number: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    candidate_number: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    school_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    credits: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    last_credit_reset: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    refresh_tokens: Mapped[list["RefreshToken"]] = relationship("RefreshToken", back_populates="user", cascade="all, delete-orphan")
    submissions: Mapped[list["StudentSubmission"]] = relationship("StudentSubmission", back_populates="user")
    cohorts: Mapped[list["TeacherCohort"]] = relationship("TeacherCohort", back_populates="teacher", cascade="all, delete-orphan")
    students_mapped: Mapped[list["TeacherStudentLink"]] = relationship(
        "TeacherStudentLink",
        foreign_keys="[TeacherStudentLink.teacher_id]",
        back_populates="teacher",
        cascade="all, delete-orphan"
    )
    teachers_mapped: Mapped[list["TeacherStudentLink"]] = relationship(
        "TeacherStudentLink",
        foreign_keys="[TeacherStudentLink.student_id]",
        back_populates="student",
        cascade="all, delete-orphan"
    )
