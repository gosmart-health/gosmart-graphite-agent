"""Cryptographic primitives: Argon2id passwords, SHA-256 API keys, CSRF tokens, JWTs, and env substitution."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from dotenv import dotenv_values

from gosmart_graphite_agent.core.config import Settings, _resolve_env_files, get_settings

_password_hasher = PasswordHasher()
_ENV_VAR_SUB_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return _password_hasher.verify(hashed_password, plain_password)
    except VerifyMismatchError, Exception:
        return False


def hash_token(raw_token: str) -> str:
    """Compute a deterministic SHA-256 hex digest of an opaque token or API key."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def hash_api_key(raw_api_key: str) -> str:
    """Compute a deterministic SHA-256 hex digest of a raw API key."""
    return hash_token(raw_api_key)


def generate_csrf_token() -> str:
    """Generate a random URL-safe CSRF token for HTML form protection."""
    return secrets.token_urlsafe(32)


def verify_csrf_token(expected_token: Optional[str], provided_token: Optional[str]) -> bool:
    """Verify a submitted CSRF token against the cookie value using constant-time comparison."""
    if not expected_token or not provided_token:
        return False
    return hmac.compare_digest(expected_token.strip(), provided_token.strip())


def generate_api_key(prefix: Optional[str] = None) -> Tuple[str, str, str]:
    """Generate a secure API key returning ``(raw_key, visible_prefix, sha256_hash)``."""
    settings = get_settings()
    base_prefix = prefix or settings.API_KEY_PREFIX
    key_id_part = secrets.token_hex(4)
    visible_prefix = f"{base_prefix}{key_id_part}"
    secret_part = secrets.token_urlsafe(32)
    raw_key = f"{visible_prefix}_{secret_part}"
    return raw_key, visible_prefix, hash_api_key(raw_key)


def create_access_token(
    data: Dict[str, Any],
    expires_delta: Optional[timedelta] = None,
    *,
    settings: Optional[Settings] = None,
) -> str:
    """Generate a signed JWT access token containing user claims and expiration."""
    cfg = settings or get_settings()
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta or timedelta(minutes=cfg.JWT_ACCESS_TOKEN_EXPIRE_MINUTES))

    to_encode.update(
        {
            "iat": int(now.timestamp()),
            "exp": int(expire.timestamp()),
            "token_type": "access",
        }
    )
    secret = cfg.JWT_SECRET_KEY.get_secret_value()
    return jwt.encode(to_encode, secret, algorithm=cfg.JWT_ALGORITHM)


def decode_token(
    token: str,
    verify_exp: bool = True,
    *,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Decode and validate a signed JWT token."""
    cfg = settings or get_settings()
    secret = cfg.JWT_SECRET_KEY.get_secret_value()
    return jwt.decode(
        token,
        secret,
        algorithms=[cfg.JWT_ALGORITHM],
        options={"verify_exp": verify_exp},
    )


def _load_dotenv_lookup() -> Dict[str, str]:
    """Load key/value pairs from project .env files as a fallback to os.environ."""
    merged: Dict[str, str] = {}
    for env_path in _resolve_env_files():
        if env_path.is_file():
            try:
                for key, val in dotenv_values(env_path).items():
                    if key and val is not None:
                        merged[str(key)] = str(val)
            except Exception:
                continue
    return merged


def resolve_env_placeholders(
    value: str,
    *,
    environ: Optional[Dict[str, str]] = None,
    missing_default: str = "",
) -> Tuple[str, bool]:
    """Expand ``${VAR_NAME}`` placeholders using ``os.environ`` with ``.env`` file fallback.

    Returns ``(resolved_value, had_missing_var)``.
    """
    if "${" not in value:
        return value, False

    if environ is not None:
        source: Dict[str, str] = environ
    else:
        source = _load_dotenv_lookup()
        source.update(os.environ)

    had_missing = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal had_missing
        var_name = match.group(1)
        val = source.get(var_name)
        if val is None or not str(val).strip():
            had_missing = True
            return missing_default
        return str(val).strip()

    resolved = _ENV_VAR_SUB_RE.sub(_replace, value)
    return resolved, had_missing
