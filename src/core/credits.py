from datetime import datetime
from src.db.models import User

DEFAULT_FREE_CREDITS: int = 10


def refresh_user_credits_if_needed(user: User) -> bool:
    """
    Checks if user's credits need daily reset.
    Resets to 10 if calendar date has rolled over or >= 24h elapsed since last reset.
    Returns True if credits were reset, False otherwise.
    """
    now = datetime.utcnow()
    last = user.last_credit_reset or user.created_at

    # Check if a new calendar day has started or 24h passed
    if now.date() > last.date() or (now - last).total_seconds() >= 86400:
        user.credits = DEFAULT_FREE_CREDITS
        user.last_credit_reset = now
        return True

    return False


def format_user_dict(user: User) -> dict:
    """Standardizes user dictionary output with credit and role information."""
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "auth_provider": user.auth_provider,
        "avatar_url": user.avatar_url,
        "role": getattr(user, "role", "student") or "student",
        "teacher_code": getattr(user, "teacher_code", None),
        "class_name": getattr(user, "class_name", None),
        "credits": user.credits,
        "last_credit_reset": user.last_credit_reset.isoformat() if user.last_credit_reset else None,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }
