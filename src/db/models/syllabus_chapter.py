import uuid
from sqlalchemy import String, Integer, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from src.db.models.base import Base

class SyllabusChapter(Base):
    __tablename__ = "syllabus_chapters"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    subject_code: Mapped[str] = mapped_column(String(10), default="WST01", nullable=False)
    chapter_number: Mapped[str] = mapped_column(String(50), nullable=False) # e.g. "Chapter 1 Part 1"
    chapter_title: Mapped[str] = mapped_column(String(200), nullable=False) # e.g. "Statistical measures for discrete data"
    topics: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (
        Index("ix_syllabus_subject_chapter", "subject_code", "chapter_number", unique=True),
    )
