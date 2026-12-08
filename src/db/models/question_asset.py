import uuid
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db.models.base import Base

if TYPE_CHECKING:
    from src.db.models.question import Question
    from src.db.models.question_part import QuestionPart

class QuestionAsset(Base):
    __tablename__ = "question_assets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    question_id: Mapped[str] = mapped_column(String(36), ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True)
    part_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("question_parts.id", ondelete="SET NULL"), nullable=True, index=True)
    asset_type: Mapped[str] = mapped_column(String(30), default="diagram", nullable=False) # diagram, table, graph
    image_path: Mapped[str] = mapped_column(String(500), nullable=False)
    caption: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    question: Mapped["Question"] = relationship("Question", foreign_keys=[question_id], back_populates="assets")
    part: Mapped[Optional["QuestionPart"]] = relationship("QuestionPart", foreign_keys=[part_id], back_populates="assets")
