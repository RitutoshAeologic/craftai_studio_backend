from typing import Optional
from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import HTMLResponse
from app.core.auth import get_current_user, invalidate_token, mark_user_deleted
from app.core.supabase_client import get_supabase_admin
from app.core.logging import logger

router = APIRouter(tags=["Auth"])


@router.delete("/auth/account")
async def delete_account(
    current_user: dict = Depends(get_current_user),
    authorization: Optional[str] = Header(None),
):
    """
    Permanently deletes the authenticated user's Supabase Auth account,
    purges their generated Storage assets, and cascades DB deletion across
    wallets, jobs, collections, and characters.
    """
    user_id = current_user.get("user_id") or current_user.get("id")
    if not user_id or user_id == "00000000-0000-0000-0000-000000000000":
        raise HTTPException(status_code=401, detail="Authentication required to delete account.")

    try:
        admin = get_supabase_admin()
        # Best-effort purge of user's Storage assets before cascade deletes `jobs`
        try:
            jobs_res = (
                admin.table("jobs")
                .select("preview_url, preview_image_url, master_image_url")
                .eq("user_id", user_id)
                .execute()
            )
            storage_paths = []
            for row in (jobs_res.data or []):
                for key in ("preview_url", "preview_image_url", "master_image_url"):
                    u = str(row.get(key) or "")
                    if "user_generations/" in u:
                        path = u.split("user_generations/")[-1].split("?")[0]
                        if path:
                            storage_paths.append(path)
            if storage_paths:
                admin.storage.from_("user_generations").remove(list(set(storage_paths)))
        except Exception as storage_err:
            logger.debug(f"[Auth] Storage cleanup skipped during account deletion: {storage_err}")

        # Clean up royalty_transactions (no ON DELETE CASCADE in initial schema)
        # so admin.delete_user does not fail with a PostgreSQL FK violation.
        try:
            admin.table("royalty_transactions").delete().or_(
                f"buyer_user_id.eq.{user_id},creator_user_id.eq.{user_id}"
            ).execute()
        except Exception as rt_err:
            logger.debug(f"[Auth] royalty_transactions cleanup skipped: {rt_err}")

        admin.auth.admin.delete_user(user_id)
        mark_user_deleted(str(user_id))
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


@router.get("/auth/callback", response_class=HTMLResponse)
async def auth_callback():
    """
    Web landing page for Supabase email verification & password recovery links.
    Automatically attempts to deep-link into CraftAI Studio while providing a
    user-gesture button so mobile Chrome/Safari and desktop browsers never show
    a blank page.
    """
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>CraftAI Studio — Email Verified</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 24px;
      background: radial-gradient(circle at 20% 15%, rgba(168, 85, 247, 0.28), transparent 45%),
                  radial-gradient(circle at 80% 85%, rgba(251, 146, 60, 0.18), transparent 45%),
                  #0a0a0f;
      color: #ffffff;
      font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
    }
    .card {
      width: 100%;
      max-width: 400px;
      background: rgba(255, 255, 255, 0.06);
      border: 1px solid rgba(255, 255, 255, 0.12);
      border-radius: 28px;
      padding: 36px 26px;
      text-align: center;
      backdrop-filter: blur(24px);
    }
    .badge {
      width: 60px;
      height: 60px;
      margin: 0 auto 20px;
      border-radius: 50%;
      display: flex;
      align-items: center;
      justify-content: center;
      background: linear-gradient(135deg, #c084fc, #fdba74);
      color: #0a0a0f;
      font-size: 28px;
      font-weight: 700;
    }
    h1 { font-size: 22px; font-weight: 700; margin-bottom: 10px; }
    p { font-size: 14px; color: rgba(255, 255, 255, 0.72); line-height: 1.5; margin-bottom: 26px; }
    .btn {
      display: block;
      width: 100%;
      padding: 16px 20px;
      border-radius: 999px;
      background: linear-gradient(90deg, #c084fc, #f472b6, #fdba74);
      color: #0a0a0f;
      font-size: 15px;
      font-weight: 700;
      text-decoration: none;
      transition: opacity 0.15s ease;
    }
    .btn:active { opacity: 0.85; }
    .btn-secondary {
      display: block;
      width: 100%;
      margin-top: 12px;
      padding: 14px 20px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.08);
      border: 1px solid rgba(255, 255, 255, 0.14);
      color: #ffffff;
      font-size: 14px;
      font-weight: 600;
      text-decoration: none;
    }
    .hint { margin-top: 16px; font-size: 12px; color: rgba(255, 255, 255, 0.56); line-height: 1.45; }
  </style>
</head>
<body>
  <div class="card">
    <div class="badge">✓</div>
    <h1 id="title">Email Verified!</h1>
    <p id="subtitle">Your account is confirmed. Tap below to open CraftAI Studio and sign in.</p>
    <a id="open-app" class="btn" href="craftaistudio://login-callback">Open CraftAI Studio App</a>
    <a id="open-web" class="btn-secondary" href="https://137.23.35.118.sslip.io/auth/login" target="_top" style="display:none;">Continue on Web</a>
    <div id="hint" class="hint">If the app doesn’t open automatically, tap the button above.</div>
  </div>
  <script>
    (function () {
      var search = window.location.search || "";
      var hash = window.location.hash ? window.location.hash.replace(/^#/, "") : "";
      var suffix = search + (window.location.hash || "");
      var intentQuery = search;
      if (hash) {
        intentQuery += (intentQuery ? "&" : "?") + hash;
      }
      var isAndroid = /Android/i.test(navigator.userAgent);
      var isMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
      var webLoginUrl = "https://137.23.35.118.sslip.io/auth/login" + suffix;
      var customScheme = "craftaistudio://login-callback" + suffix;
      var androidIntent = "intent://login-callback" + intentQuery + "#Intent;scheme=craftaistudio;package=com.aeologic.craftaistudio;S.browser_fallback_url=" + encodeURIComponent(webLoginUrl) + ";end";

      var btn = document.getElementById("open-app");
      var webBtn = document.getElementById("open-web");
      var hint = document.getElementById("hint");
      btn.setAttribute("href", customScheme);
      webBtn.setAttribute("href", webLoginUrl);

      if (suffix.indexOf("type=recovery") !== -1) {
        document.getElementById("title").textContent = "Reset Password";
        document.getElementById("subtitle").textContent = "Tap below to open CraftAI Studio and set your new password.";
      }

      if (!isMobile) {
        webBtn.style.display = "block";
        hint.textContent = "On desktop or if the mobile app is not installed, use Continue on Web.";
      }

      btn.addEventListener("click", function (e) {
        if (isAndroid) {
          e.preventDefault();
          window.location.href = customScheme;
          setTimeout(function () {
            if (!document.hidden) {
              window.location.href = androidIntent;
            }
          }, 350);
        }
        setTimeout(function () {
          if (!document.hidden) {
            webBtn.style.display = "block";
            hint.textContent = "Could not open the app automatically. Please open CraftAI Studio manually or Continue on Web.";
          }
        }, 1200);
      });

      if (isMobile) {
        setTimeout(function () {
          window.location.href = customScheme;
        }, 300);
      }
    })();
  </script>
</body>
</html>"""
    return HTMLResponse(content=html)
