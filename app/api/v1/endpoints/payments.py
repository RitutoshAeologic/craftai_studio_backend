import hashlib
import hmac
import logging
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
import httpx

from app.core.auth import get_current_user
from app.core.config import settings
from app.core.supabase_client import get_supabase_client

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Payments"])

_DEV_USER_ID = "00000000-0000-0000-0000-000000000000"


class CreateOrderRequest(BaseModel):
    package_id: str


class VerifyPaymentRequest(BaseModel):
    package_id: str
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


def _require_real_user(current_user: dict) -> str:
    uid = str(current_user.get("id") or "")
    if not uid or uid == _DEV_USER_ID:
        raise HTTPException(status_code=401, detail="Please sign in to purchase credits.")
    return uid


def _fetch_package(supabase, package_id: str) -> dict:
    res = (
        supabase.table("credit_packages")
        .select("*")
        .eq("package_id", package_id)
        .eq("is_active", True)
        .limit(1)
        .execute()
    )
    if not res.data:
        raise HTTPException(status_code=404, detail="Selected credit package not found.")
    return res.data[0]


@router.post("/payments/create-order")
async def create_razorpay_order(
    req: CreateOrderRequest,
    current_user: dict = Depends(get_current_user),
):
    """Creates a server-authoritative Razorpay order for a credit package."""
    user_id = _require_real_user(current_user)
    if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
        raise HTTPException(status_code=503, detail="Razorpay gateway is not configured on the server.")

    supabase = get_supabase_client()
    pkg = _fetch_package(supabase, req.package_id)
    amount_inr = float(pkg.get("price_inr") or 0)
    amount_paise = int(round(amount_inr * 100))
    total_credits = int(pkg.get("credits") or 0) + int(pkg.get("bonus_credits") or 0)
    if amount_paise <= 0 or total_credits <= 0:
        raise HTTPException(status_code=400, detail="Invalid credit package pricing.")

    async with httpx.AsyncClient(timeout=15.0) as client:
        rzp_res = await client.post(
            "https://api.razorpay.com/v1/orders",
            auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET),
            json={
                "amount": amount_paise,
                "currency": "INR",
                "receipt": f"craftai_{user_id[:8]}_{req.package_id[:16]}",
                "notes": {
                    "user_id": user_id,
                    "package_id": req.package_id,
                    "credits": str(total_credits),
                },
            },
        )
    if rzp_res.status_code >= 400:
        logger.error(f"[Payments] Razorpay order create failed ({rzp_res.status_code}): {rzp_res.text}")
        raise HTTPException(status_code=502, detail="Could not initialize Razorpay order. Please try again.")

    order_data = rzp_res.json()
    order_id = str(order_data.get("id") or "")

    try:
        supabase.table("payment_transactions").insert(
            {
                "user_id": user_id,
                "package_id": req.package_id,
                "razorpay_order_id": order_id,
                "amount_inr": amount_inr,
                "credits_credited": total_credits,
                "currency": "INR",
                "status": "created",
                "payment_method": "razorpay",
            }
        ).execute()
    except Exception as e:
        logger.warning(f"[Payments] Could not record pending transaction: {e}")

    return {
        "order_id": order_id,
        "amount_paise": amount_paise,
        "currency": "INR",
        "key_id": settings.RAZORPAY_KEY_ID,
        "package_name": pkg.get("name", "Credit Pack"),
        "total_credits": total_credits,
    }


@router.post("/payments/verify")
async def verify_razorpay_payment(
    req: VerifyPaymentRequest,
    current_user: dict = Depends(get_current_user),
):
    """Verifies Razorpay HMAC signature and atomically credits user wallet + ledger."""
    user_id = _require_real_user(current_user)
    if not settings.RAZORPAY_KEY_SECRET:
        raise HTTPException(status_code=503, detail="Razorpay secret is not configured on the server.")

    expected_sig = hmac.new(
        settings.RAZORPAY_KEY_SECRET.encode("utf-8"),
        f"{req.razorpay_order_id}|{req.razorpay_payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_sig, req.razorpay_signature):
        raise HTTPException(status_code=400, detail="Payment signature verification failed.")

    supabase = get_supabase_client()

    # Idempotency check: prevent duplicate credit grants for the same payment_id
    existing = (
        supabase.table("payment_transactions")
        .select("id,status,credits_credited")
        .eq("razorpay_payment_id", req.razorpay_payment_id)
        .limit(1)
        .execute()
    )
    if existing.data and existing.data[0].get("status") == "paid":
        return {
            "status": "paid",
            "already_credited": True,
            "credits_credited": int(existing.data[0].get("credits_credited") or 0),
        }

    pkg = _fetch_package(supabase, req.package_id)
    total_credits = int(pkg.get("credits") or 0) + int(pkg.get("bonus_credits") or 0)
    amount_inr = float(pkg.get("price_inr") or 0)

    # Atomically claim razorpay_payment_id on payment_transactions BEFORE crediting wallet
    # (prevents double-crediting under concurrent verify calls via UNIQUE razorpay_payment_id)
    try:
        tx_res = (
            supabase.table("payment_transactions")
            .update(
                {
                    "razorpay_payment_id": req.razorpay_payment_id,
                    "razorpay_signature": req.razorpay_signature,
                    "status": "paid",
                }
            )
            .eq("razorpay_order_id", req.razorpay_order_id)
            .eq("user_id", user_id)
            .neq("status", "paid")
            .execute()
        )
        if not tx_res.data:
            supabase.table("payment_transactions").insert(
                {
                    "user_id": user_id,
                    "package_id": req.package_id,
                    "razorpay_order_id": req.razorpay_order_id,
                    "razorpay_payment_id": req.razorpay_payment_id,
                    "razorpay_signature": req.razorpay_signature,
                    "amount_inr": amount_inr,
                    "credits_credited": total_credits,
                    "currency": "INR",
                    "status": "paid",
                    "payment_method": "razorpay",
                }
            ).execute()
    except Exception as claim_err:
        err_str = str(claim_err).lower()
        if "duplicate" in err_str or "unique" in err_str or "23505" in err_str:
            return {
                "status": "paid",
                "already_credited": True,
                "credits_credited": total_credits,
            }
        raise HTTPException(status_code=409, detail="Payment already processed.")

    # Credit purchased_balance in wallets
    w_res = (
        supabase.table("wallets")
        .select("purchased_balance,earned_royalty_balance,free_daily_balance")
        .eq("user_id", user_id)
        .limit(1)
        .execute()
    )
    if w_res.data:
        row = w_res.data[0]
        new_purchased = float(row.get("purchased_balance") or 0) + total_credits
        new_total = (
            new_purchased
            + float(row.get("earned_royalty_balance") or 0)
            + float(row.get("free_daily_balance") or 0)
        )
        supabase.table("wallets").update({"purchased_balance": new_purchased}).eq("user_id", user_id).execute()
    else:
        new_purchased = float(total_credits)
        new_total = new_purchased
        supabase.table("wallets").insert(
            {
                "user_id": user_id,
                "purchased_balance": new_purchased,
                "earned_royalty_balance": 0.0,
                "free_daily_balance": 0.0,
            }
        ).execute()

    # Record ledger entry
    try:
        supabase.table("wallet_ledger").insert(
            {
                "user_id": user_id,
                "amount": float(total_credits),
                "balance_after": new_total,
                "event_type": "purchase",
                "description": f"{pkg.get('name', 'Credit Pack')} (+{total_credits} Credits)",
                "reference_id": req.razorpay_payment_id,
            }
        ).execute()
    except Exception as e:
        logger.warning(f"[Payments] Ledger insert notice: {e}")

    return {
        "status": "paid",
        "already_credited": False,
        "credits_credited": total_credits,
        "new_balance": new_total,
    }
