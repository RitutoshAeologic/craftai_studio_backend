from typing import Optional
from fastapi import APIRouter, Depends, Header, HTTPException
from app.core.auth import get_current_user, invalidate_token
from app.core.supabase_client import get_supabase_admin
from app.core.logging import logger

router = APIRouter(tags=["Auth"])


@router.delete("/auth/account")
async def delete_account(
    current_user: dict = Depends(get_current_user),
    authorization: Optional[str] = Header(None),
):
    """
    Permanently deletes the authenticated user's Supabase Auth account
    and cascades deletion across wallets, jobs, collections, and characters.
    """
    user_id = current_user.get("user_id") or current_user.get("id")
    if not user_id or user_id == "00000000-0000-0000-0000-000000000000":
        raise HTTPException(status_code=401, detail="Authentication required to delete account.")

    try:
        admin = get_supabase_admin()
        admin.auth.admin.delete_user(user_id)
        if authorization and authorization.startswith("Bearer "):
            invalidate_token(authorization.split()[1])
        logger.info(f"[Auth] Permanently deleted account {user_id}")
        return {"status": "success", "message": "Account deleted permanently"}
    except Exception as e:
        logger.error(f"[Auth] Account deletion failed for {user_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail="Could not delete account right now. Please try again or contact support.",
        )

@router.post("/auth/signout")
async def sign_out(authorization: Optional[str] = Header(None)):
    """
    Invalidates session token in server-side memory cache and terminates active session.
    Safe and idempotent — works for authenticated users and anonymous sessions without throwing errors.
    """
    token_invalidated = False
    if authorization and authorization.startswith("Bearer "):
        token = authorization.split()[1]
        token_invalidated = invalidate_token(token)
        try:
            admin = get_supabase_admin()
            # Attempt admin session revocation if supported by client
            if hasattr(admin.auth, "admin") and hasattr(admin.auth.admin, "sign_out"):
                admin.auth.admin.sign_out(token)
            elif hasattr(admin.auth, "sign_out"):
                admin.auth.sign_out()
        except Exception as e:
            logger.debug(f"Notice on Supabase remote sign_out: {e}")

    logger.info(f"[Auth] Signout processed (token_invalidated={token_invalidated})")
    return {
        "status": "success",
        "message": "Signed out successfully",
        "cache_cleared": token_invalidated
    }
