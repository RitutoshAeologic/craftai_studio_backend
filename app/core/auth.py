import time
from typing import Optional, Dict, Any
from fastapi import Header, HTTPException, status
from app.core.config import settings
from app.core.supabase_client import get_supabase_admin
from app.core.logging import logger

# In-memory token cache to prevent hitting Supabase on every single sub-second request
# Key: token_str -> Value: (user_dict, expire_timestamp)
_TOKEN_CACHE: Dict[str, tuple] = {}
_DELETED_USERS: set[str] = set()
CACHE_TTL_SECONDS = 30  # Short TTL so cross-worker revocations propagate quickly


def mark_user_deleted(user_id: Optional[str]) -> None:
    if not user_id:
        return
    uid = str(user_id)
    _DELETED_USERS.add(uid)
    stale = [tok for tok, (u, _) in _TOKEN_CACHE.items() if str(u.get("user_id")) == uid]
    for tok in stale:
        _TOKEN_CACHE.pop(tok, None)


def is_user_deleted(user_id: Optional[str]) -> bool:
    return bool(user_id and str(user_id) in _DELETED_USERS)

async def get_current_user(
    authorization: Optional[str] = Header(None)
) -> Dict[str, Any]:
    """
    Dual-mode Supabase Authentication:
    - If valid Bearer token supplied: authenticates against Supabase and returns user profile.
    - If omitted or invalid during development: falls back to dev session without blocking tests.
    """
    dev_user = {
        "user_id": "00000000-0000-0000-0000-000000000000",
        "email": "dev@craftai.studio",
        "role": "authenticated",
        "is_dev": True
    }

    is_prod = getattr(settings, "ENVIRONMENT", "development").strip().lower() == "production"

    if not authorization:
        if is_prod:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
            )
        # Dev fallback when testing from studio without login
        return dev_user

    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        if is_prod:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid authorization header",
            )
        return dev_user

    token = parts[1]

    # 1. Check local in-memory cache
    now = time.time()
    if token in _TOKEN_CACHE:
        cached_user, expire_at = _TOKEN_CACHE[token]
        if is_user_deleted(cached_user.get("user_id")):
            _TOKEN_CACHE.pop(token, None)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Account has been deleted. Please sign in again.",
            )
        if now < expire_at:
            return cached_user

    # 2. Verify with Supabase Auth
    try:
        admin = get_supabase_admin()
        res = admin.auth.get_user(token)
        if res and res.user:
            if is_user_deleted(res.user.id):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Account has been deleted.",
                )
            user_data = {
                "user_id": res.user.id,
                "email": res.user.email,
                "role": res.user.role or "authenticated",
                "is_dev": False
            }
            _TOKEN_CACHE[token] = (user_data, now + CACHE_TTL_SECONDS)
            return user_data
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"Token verification notice: {e}")

    if is_prod:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token",
        )
    return dev_user

def invalidate_token(token: str) -> bool:
    """Invalidates cached token during logout/session revocation."""
    if token in _TOKEN_CACHE:
        del _TOKEN_CACHE[token]
        return True
    return False

