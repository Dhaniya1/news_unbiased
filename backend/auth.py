import base64
from collections import deque
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Optional

from dependencies import get_db
from dotenv import load_dotenv
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from models import User
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_PBKDF2_ALGORITHM = "sha256"
_PBKDF2_ITERATIONS = 600_000
_JWT_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
_EPHEMERAL_FALLBACK_SECRET: Optional[str] = None
_API_KEY_ENC_PREFIX = "enc$v1$"
_RATE_LIMIT_MAX_BUCKETS = 10_000
_rate_limit_lock = threading.Lock()
_rate_limit_buckets: dict[tuple[str, str], deque[float]] = {}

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


_DUMMY_PASSWORD_HASH = hash_password("NewsUnbiasedDummyTimingGuard!2026")


def verify_dummy_password(password: str) -> None:
    """Run constant-work PBKDF2 verification when an email is unknown to resist timing enumeration."""
    verify_password(password, _DUMMY_PASSWORD_HASH)


def _derive_api_key_subkeys() -> tuple[bytes, bytes]:
    if "API_KEY_ENCRYPTION_KEY" not in os.environ:
        load_dotenv(Path(__file__).resolve().parent / ".env", override=False)
    master = os.getenv("API_KEY_ENCRYPTION_KEY", "").strip() or _get_jwt_secret()
    master_bytes = master.encode("utf-8")
    enc_key = hmac.new(master_bytes, b"news-unbiased:api-key-enc:v1", hashlib.sha256).digest()
    mac_key = hmac.new(master_bytes, b"news-unbiased:api-key-mac:v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _xor_keystream(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    output = bytearray(len(data))
    offset = 0
    counter = 0
    while offset < len(data):
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunk_len = min(len(block), len(data) - offset)
        for i in range(chunk_len):
            output[offset + i] = data[offset + i] ^ block[i]
        offset += chunk_len
        counter += 1
    return bytes(output)


def encrypt_api_key(plaintext_key: str) -> str:
    """Encrypt a user's Google API key at rest using authenticated Encrypt-then-MAC."""
    cleaned = plaintext_key.strip()
    enc_key, mac_key = _derive_api_key_subkeys()
    nonce = secrets.token_bytes(16)
    ciphertext = _xor_keystream(enc_key, nonce, cleaned.encode("utf-8"))
    mac = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    return f"{_API_KEY_ENC_PREFIX}{nonce.hex()}${ciphertext.hex()}${mac.hex()}"


def decrypt_api_key(stored_value: Optional[str]) -> Optional[str]:
    """Decrypt an encrypted user API key (supporting legacy plaintext rows safely)."""
    if not stored_value:
        return None
    cleaned = stored_value.strip()
    if not cleaned:
        return None
    if not cleaned.startswith(_API_KEY_ENC_PREFIX):
        return cleaned

    remainder = cleaned[len(_API_KEY_ENC_PREFIX) :]
    try:
        nonce_hex, ct_hex, mac_hex = remainder.split("$", 2)
        nonce = bytes.fromhex(nonce_hex)
        ciphertext = bytes.fromhex(ct_hex)
        actual_mac = bytes.fromhex(mac_hex)
    except (ValueError, TypeError):
        logger.warning("Malformed encrypted API key envelope in database")
        return None

    enc_key, mac_key = _derive_api_key_subkeys()
    expected_mac = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(actual_mac, expected_mac):
        logger.warning("Encrypted API key failed MAC verification")
        return None

    try:
        return _xor_keystream(enc_key, nonce, ciphertext).decode("utf-8").strip()
    except UnicodeDecodeError:
        logger.warning("Decrypted API key contained invalid UTF-8")
        return None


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
        "token_type": "access",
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

    token_type = payload.get("token_type")
    if token_type is not None and token_type != "access":
        raise ValueError("Invalid token type.")

    return payload


def get_client_ip(request: Request) -> str:
    """Return client IP safely without trusting spoofable proxy headers by default."""
    if os.getenv("TRUST_PROXY_HEADERS", "").strip().lower() == "true":
        forwarded = request.headers.get("x-forwarded-for", "")
        first_hop = forwarded.split(",", 1)[0].strip()
        if first_hop:
            return first_hop
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def check_rate_limit(bucket: str, identifier: str, limit: int, window_seconds: float) -> None:
    """Enforce a bounded sliding-window rate limit or raise HTTP 429."""
    now = time.monotonic()
    cutoff = now - window_seconds
    key = (bucket, identifier)
    with _rate_limit_lock:
        if key not in _rate_limit_buckets and len(_rate_limit_buckets) >= _RATE_LIMIT_MAX_BUCKETS:
            oldest = next(iter(_rate_limit_buckets), None)
            if oldest is not None:
                _rate_limit_buckets.pop(oldest, None)

        timestamps = _rate_limit_buckets.get(key)
        if timestamps is None:
            timestamps = deque()
            _rate_limit_buckets[key] = timestamps

        while timestamps and timestamps[0] <= cutoff:
            timestamps.popleft()

        if len(timestamps) >= limit:
            retry_after = max(1, int(window_seconds - (now - timestamps[0])) + 1)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please wait a moment and try again.",
                headers={"Retry-After": str(retry_after)},
            )

        timestamps.append(now)


def reset_rate_limits() -> None:
    """Clear in-memory rate-limit counters (intended for unit tests)."""
    with _rate_limit_lock:
        _rate_limit_buckets.clear()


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
        if user_id <= 0:
            raise ValueError("Invalid subject ID.")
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
