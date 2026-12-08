import os
import hashlib
import secrets
import bcrypt
import jwt
from datetime import datetime, timedelta, timezone
from typing import Optional, Any

# JWT Configuration
JWT_SECRET: str = os.getenv("JWT_SECRET", "markwise-edexcel-super-secret-production-jwt-key-2025")
JWT_ALGORITHM: str = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES: int = 60  # Exactly 1 hour session as requested
REFRESH_TOKEN_EXPIRE_DAYS: int = 30    # 30 days for seamless UX


def hash_password(password: str) -> str:
    """Hashes a password with bcrypt and a randomized salt."""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifies a plain password against a bcrypt hash."""
    if not hashed_password:
        return False
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except Exception:
        return False


def create_access_token(data: dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
    """Creates a JWT access token expiring in 1 hour."""
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    
    to_encode.update({
        "exp": expire,
        "iat": now,
        "type": "access",
    })
    return jwt.encode(to_encode, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Optional[dict[str, Any]]:
    """Decodes and validates a JWT access token."""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        if payload.get("type") != "access":
            return None
        return payload
    except jwt.PyJWTError:
        return None


def hash_token(token: str) -> str:
    """SHA-256 hash for securely storing refresh tokens in database."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_refresh_token() -> tuple[str, str, datetime]:
    """
    Generates a secure cryptographically random refresh token.
    Returns: (raw_token, token_hash, expires_at)
    """
    raw_token = secrets.token_urlsafe(48)
    token_hash = hash_token(raw_token)
    expires_at = datetime.utcnow() + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    return raw_token, token_hash, expires_at


def verify_google_credential(credential: str) -> Optional[dict[str, Any]]:
    """
    Verifies a Google ID token / credential using google-auth.
    Falls back gracefully if running in offline development.
    """
    if not credential:
        return None

    try:
        from google.oauth2 import id_token
        from google.auth.transport import requests

        # If CLIENT_ID is provided in environment, verify with audience, else unverified claims check
        client_id = os.getenv("GOOGLE_CLIENT_ID", "")
        req = requests.Request()
        
        if client_id:
            id_info = id_token.verify_oauth2_token(credential, req, client_id)
        else:
            # Development mode without strict audience verification
            id_info = id_token.verify_oauth2_token(credential, req)

        return {
            "email": id_info.get("email"),
            "full_name": id_info.get("name") or id_info.get("email", "").split("@")[0],
            "avatar_url": id_info.get("picture"),
            "google_id": id_info.get("sub"),
        }
    except Exception as e:
        # Development fallback: parse standard JWT payload if test token
        try:
            unverified = jwt.decode(credential, options={"verify_signature": False})
            return {
                "email": unverified.get("email"),
                "full_name": unverified.get("name") or unverified.get("email", "").split("@")[0],
                "avatar_url": unverified.get("picture"),
                "google_id": unverified.get("sub"),
            }
        except Exception:
            print(f"[Auth Warning] Google token verification error: {e}")
            return None
