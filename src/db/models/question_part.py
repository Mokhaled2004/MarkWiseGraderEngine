import uuid
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Integer, Text, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db.models.base import Base

if TYPE_CHECKING:
    from src.db.models.question import Question
    from src.db.models.mark_scheme_item import MarkSchemeItem
    from src.db.models.question_asset import QuestionAsset

class QuestionPart(Base):
    __tablename__ = "question_parts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    question_id: Mapped[str] = mapped_column(String(36), ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(50), nullable=False)           # e.g. "(a)", "(b)(i)", "(c)(ii)"
    full_identifier: Mapped[str] = mapped_column(String(100), nullable=False) # e.g. "1(a)", "3(b)(ii)"
    text_md: Mapped[str] = mapped_column(Text, nullable=False)               # Question prompt with LaTeX equations
    marks_available: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    command_word: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    answer_type: Mapped[str] = mapped_column(String(100), default="numeric", nullable=False) # numeric, algebraic, show_that, text
    topic_tag: Mapped[str] = mapped_column(String(255), default="General", nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    question: Mapped["Question"] = relationship("Question", back_populates="parts")
    mark_scheme_item: Mapped[Optional["MarkSchemeItem"]] = relationship(
        "MarkSchemeItem",
        back_populates="part",
        uselist=False,
        cascade="all, delete-orphan"
    )
    assets: Mapped[list["QuestionAsset"]] = relationship(
        "QuestionAsset",
        foreign_keys="[QuestionAsset.part_id]",
        back_populates="part",
        cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_question_parts_identifier", "question_id", "order_index", unique=True),
    )
