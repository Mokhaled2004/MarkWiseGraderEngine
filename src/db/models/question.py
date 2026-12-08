import uuid
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Integer, Text, ForeignKey, Index, JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db.models.base import Base

if TYPE_CHECKING:
    from src.db.models.exam_paper import ExamPaper
    from src.db.models.question_part import QuestionPart
    from src.db.models.question_asset import QuestionAsset

class Question(Base):
    __tablename__ = "questions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    paper_id: Mapped[str] = mapped_column(String(36), ForeignKey("exam_papers.id", ondelete="CASCADE"), nullable=False, index=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)            # e.g. 1, 2, 3
    stem_md: Mapped[str] = mapped_column(Text, default="", nullable=False)  # Shared problem statement / context
    page_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    page_numbers: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=True)
    total_marks: Mapped[int] = mapped_column(Integer, default=0, nullable=False) # Sum of all its parts

    paper: Mapped["ExamPaper"] = relationship("ExamPaper", back_populates="questions")
    parts: Mapped[list["QuestionPart"]] = relationship(
        "QuestionPart",
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="QuestionPart.order_index"
    )
    assets: Mapped[list["QuestionAsset"]] = relationship(
        "QuestionAsset",
        foreign_keys="[QuestionAsset.question_id]",
        back_populates="question",
        cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_questions_paper_number", "paper_id", "number", unique=True),
    )
