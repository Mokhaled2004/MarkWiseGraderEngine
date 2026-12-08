import uuid
from typing import Any, TYPE_CHECKING
from sqlalchemy import String, Text, ForeignKey, JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db.models.base import Base

if TYPE_CHECKING:
    from src.db.models.question_part import QuestionPart

class MarkSchemeItem(Base):
    __tablename__ = "mark_scheme_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    part_id: Mapped[str] = mapped_column(String(36), ForeignKey("question_parts.id", ondelete="CASCADE"), unique=True, nullable=False)
    target_answer: Mapped[str] = mapped_column(Text, default="", nullable=False)
    accepted_forms: Mapped[list[Any]] = mapped_column(JSON, default=list, nullable=False)
    mark_points: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    guidance_notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    tolerance_rule: Mapped[str] = mapped_column(String(50), default="exact", nullable=False) # exact, 3sf, awrt, oe
    raw_ms_text: Mapped[str] = mapped_column(Text, default="", nullable=False)

    part: Mapped["QuestionPart"] = relationship("QuestionPart", back_populates="mark_scheme_item")
