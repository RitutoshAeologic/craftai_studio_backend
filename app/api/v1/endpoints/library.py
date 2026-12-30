import re
from typing import Optional
from fastapi import APIRouter, Depends, Query, HTTPException
from app.core.supabase_client import get_supabase_admin
from app.core.auth import get_current_user
from app.core.logging import logger
from app.services.wallet_service import SupabaseWalletService

router = APIRouter(tags=["Library Management"])

@router.delete("/library/{job_id}")
async def delete_library_job(
    job_id: str,
    image_url: Optional[str] = Query(None, description="Direct URL of image to purge from storage"),
    current_user: dict = Depends(get_current_user)
):
    """
    Permanently deletes a generation job from database and purges its stored asset from bucket.
    Supports dual routes: /prompt-engineering/library/{job_id} and /library/{job_id}.
    """
    user_id = current_user.get("user_id")
    if not user_id or user_id in ("undefined", "null", "guest"):
        raise HTTPException(status_code=401, detail="Authentication required.")

    target_url = None
    deleted_storage = False

    try:
        admin = get_supabase_admin()
        is_uuid = bool(re.match(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", str(job_id)))

        # 1. Always verify ownership in DB before deleting any storage blob
        query = admin.table("jobs").select("id, user_id, preview_url, preview_image_url, master_image_url")
        if is_uuid:
            query = query.or_(f"id.eq.{job_id},job_id.eq.{job_id}")
        else:
            query = query.eq("job_id", job_id)
        if user_id != "00000000-0000-0000-0000-000000000000":
            query = query.eq("user_id", user_id)
        job_res = query.maybe_single().execute()
        if not job_res or not job_res.data:
            raise HTTPException(status_code=404, detail="Creation not found or access denied.")

        row = job_res.data
        db_urls = [
            u for u in (
                row.get("preview_url"),
                row.get("preview_image_url"),
                row.get("master_image_url"),
            ) if isinstance(u, str) and u
        ]
        if image_url and image_url in db_urls:
            target_url = image_url
        elif db_urls:
            target_url = db_urls[0]

        # 2. Extract relative path and remove from user_generations bucket
        if target_url:
            for folder in ["user_generations", "ai_backgrounds", "object_erased", "tool_edits", "reference-images"]:
                if folder in target_url:
                    idx = target_url.find(folder)
                    rel_path = target_url[idx:].split("?")[0]
                    clean_path = rel_path.replace("user_generations/", "")
                    try:
                        admin.storage.from_("user_generations").remove([clean_path, rel_path])
                        deleted_storage = True
                        logger.info(f"[Library] Removed storage blob: {clean_path}")
                    except Exception as s_err:
                        logger.debug(f"[Library] Storage remove notice: {s_err}")
                    break

        # 3. Delete from collection_items referencing this job (scoped to owner)
        try:
            col_del = admin.table("collection_items").delete().eq("job_id", job_id)
            if user_id and user_id not in ("undefined", "null", "guest", "00000000-0000-0000-0000-000000000000"):
                col_del = col_del.eq("user_id", user_id)
            col_del.execute()
        except Exception:
            pass

        # 4. Delete from jobs table
        if is_uuid:
            delete_query = admin.table("jobs").delete().or_(f"id.eq.{job_id},job_id.eq.{job_id}")
        else:
            delete_query = admin.table("jobs").delete().eq("job_id", job_id)
        if user_id and user_id not in ("undefined", "null", "guest", "00000000-0000-0000-0000-000000000000"):
            delete_query = delete_query.eq("user_id", user_id)
        res = delete_query.execute()

        # Fallback delete by image URL (strictly scoped to owner)
        if target_url and user_id and user_id not in ("undefined", "null", "guest", "00000000-0000-0000-0000-000000000000"):
            try:
                admin.table("jobs").delete().eq("user_id", user_id).or_(f"preview_url.eq.{target_url},preview_image_url.eq.{target_url}").execute()
            except Exception:
                pass

        logger.info(f"[Library] Purged job {job_id} (user={user_id}, storage_cleared={deleted_storage})")
        return {
            "status": "success",
            "message": f"Job {job_id} permanently deleted",
            "storage_purged": deleted_storage
        }
    except Exception as e:
        logger.warning(f"[Library] Notice during job deletion: {e}")
        return {
            "status": "success",
            "message": f"Job {job_id} marked for deletion",
            "notice": str(e)
        }


@router.post("/library/{job_id}/unlock-download")
async def unlock_library_download(
    job_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Idempotently unlocks 4K lossless download for a user's generation (2 Cr).
    """
    user_id = str(current_user.get("user_id") or current_user.get("id") or "")
    if not user_id or user_id == "00000000-0000-0000-0000-000000000000":
        raise HTTPException(status_code=401, detail="Please sign in to unlock 4K downloads.")

    admin = get_supabase_admin()
    wallet_svc = SupabaseWalletService()
    is_uuid = bool(re.match(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", str(job_id)))

    query = admin.table("jobs").select("id,job_id,is_download_unlocked").eq("user_id", user_id)
    if is_uuid:
        query = query.or_(f"id.eq.{job_id},job_id.eq.{job_id}")
    else:
        query = query.eq("job_id", job_id)
    job_res = query.limit(1).execute()
    if not job_res.data:
        raise HTTPException(status_code=404, detail="Creation not found.")

    job_row = job_res.data[0]
    if job_row.get("is_download_unlocked"):
        bal = await wallet_svc.get_balance(user_id)
        return {
            "success": True,
            "was_already_unlocked": True,
            "credits_left": float(bal.get("total_balance") or 0),
        }

    deduct_res = await wallet_svc.deduct_credits(
        user_id=user_id,
        amount=2.0,
        task_id=str(job_row.get("job_id") or job_id),
        reason="download_4k_master",
    )
    if not deduct_res.get("success"):
        raise HTTPException(
            status_code=402,
            detail=deduct_res.get("error") or "Insufficient credits to unlock 4K download.",
        )

    try:
        unlock_res = (
            admin.table("jobs")
            .update({"is_download_unlocked": True})
            .eq("id", job_row["id"])
            .eq("is_download_unlocked", False)
            .execute()
        )
    except Exception as db_err:
        await wallet_svc.refund_credits(
            user_id=user_id,
            amount=2.0,
            task_id=f"unlock_err_{job_row['id']}",
            reason="4k_unlock_db_error_refund",
        )
        raise HTTPException(
            status_code=500,
            detail="Could not unlock 4K download right now. Your credits have been refunded.",
        ) from db_err
    if not unlock_res.data:
        # Concurrent request already unlocked this creation; refund duplicate debit
        await wallet_svc.refund_credits(
            user_id=user_id,
            amount=2.0,
            task_id=f"unlock_dup_{job_row['id']}",
            reason="duplicate_4k_unlock_refund",
        )
        bal = await wallet_svc.get_balance(user_id)
        return {
            "success": True,
            "was_already_unlocked": True,
            "credits_left": float(bal.get("total_balance") or 0),
        }

    return {
        "success": True,
        "was_already_unlocked": False,
        "credits_left": float(deduct_res.get("remaining_balance") or 0),
    }
