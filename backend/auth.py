import base64
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import time
from typing import Optional

from dependencies import get_db
from dotenv import load_dotenv
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from models import User
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_PBKDF2_ALGORITHM = "sha256"
_PBKDF2_ITERATIONS = 600_000
_JWT_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
_EPHEMERAL_FALLBACK_SECRET: Optional[str] = None

_bearer_required = HTTPBearer(auto_error=False)


def _get_jwt_secret() -> str:
    global _EPHEMERAL_FALLBACK_SECRET
    if "JWT_SECRET_KEY" not in os.environ:
        load_dotenv(Path(__file__).resolve().parent / ".env", override=False)

    configured = os.getenv("JWT_SECRET_KEY", "").strip()
    if configured:
        return configured

    if _EPHEMERAL_FALLBACK_SECRET is None:
        logger.warning(
            "JWT_SECRET_KEY is not set in backend/.env; using an ephemeral secret "
            "for this process (tokens will reset on server restart)."
        )
        _EPHEMERAL_FALLBACK_SECRET = secrets.token_urlsafe(32)
    return _EPHEMERAL_FALLBACK_SECRET


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def hash_password(password: str) -> str:
    """Hash a plaintext password using salted PBKDF2-HMAC-SHA256."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        _PBKDF2_ALGORITHM,
        password.encode("utf-8"),
        salt,
        _PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_{_PBKDF2_ALGORITHM}${_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-HMAC-SHA256 hash."""
    try:
        scheme, iter_str, salt_hex, expected_hex = stored_hash.split("$", 3)
        if scheme != f"pbkdf2_{_PBKDF2_ALGORITHM}":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(expected_hex)
    except (ValueError, TypeError):
        return False

    actual = hashlib.pbkdf2_hmac(
        _PBKDF2_ALGORITHM,
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(actual, expected)


def create_access_token(user_id: int, email: str, expires_in: int = _JWT_TTL_SECONDS) -> str:
    """Create a signed HS256 JWT access token."""
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": str(user_id),
        "email": email,
        "iat": now,
        "exp": now + expires_in,
    }
    signing_input = (
        f"{_b64url_encode(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url_encode(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
    )
    sig = hmac.new(
        _get_jwt_secret().encode("utf-8"),
        signing_input.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{signing_input}.{_b64url_encode(sig)}"


def decode_access_token(token: str) -> dict:
    """Validate and decode an HS256 JWT access token."""
    if not isinstance(token, str) or token.count(".") != 2:
        raise ValueError("Invalid token format.")

    header_b64, payload_b64, sig_b64 = token.split(".", 2)
    signing_input = f"{header_b64}.{payload_b64}"

    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        actual_sig = _b64url_decode(sig_b64)
    except Exception as exc:
        raise ValueError("Malformed token encoding.") from exc

    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise ValueError("Unsupported token algorithm.")

    expected_sig = hmac.new(
        _get_jwt_secret().encode("utf-8"),
        signing_input.encode("ascii"),
        hashlib.sha256,
    ).digest()

    if not hmac.compare_digest(actual_sig, expected_sig):
        raise ValueError("Invalid token signature.")

    exp = payload.get("exp") if isinstance(payload, dict) else None
    if not isinstance(exp, (int, float)) or int(time.time()) >= int(exp):
        raise ValueError("Token has expired.")

    sub = payload.get("sub")
    if not sub:
        raise ValueError("Token missing subject.")

    return payload


def _resolve_user_from_credentials(
    credentials: Optional[HTTPAuthorizationCredentials], db: Session
) -> Optional[User]:
    if credentials is None or not credentials.credentials:
        return None
    if credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication scheme.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        payload = decode_access_token(credentials.credentials)
        user_id = int(payload["sub"])
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    User.__table__.create(bind=db.get_bind(), checkfirst=True)
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account no longer exists.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_required),
    db: Session = Depends(get_db),
) -> User:
    user = _resolve_user_from_credentials(credentials, db)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please log in and add your Google API key in your profile menu.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user
