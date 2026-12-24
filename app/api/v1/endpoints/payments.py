import hashlib
import hmac
import json
import logging
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request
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


def _fulfill_paid_order(
    supabase,
    user_id: str,
    package_id: str,
    order_id: str,
    payment_id: str,
    signature: Optional[str] = None,
) -> dict:
    """Atomically claims payment_id and credits wallet + ledger once."""
    existing = (
        supabase.table("payment_transactions")
        .select("id,status,credits_credited")
        .eq("razorpay_payment_id", payment_id)
        .limit(1)
        .execute()
    )
    if existing.data and existing.data[0].get("status") == "paid":
        return {
            "status": "paid",
            "already_credited": True,
            "credits_credited": int(existing.data[0].get("credits_credited") or 0),
        }

    pkg = _fetch_package(supabase, package_id)
    total_credits = int(pkg.get("credits") or 0) + int(pkg.get("bonus_credits") or 0)
    amount_inr = float(pkg.get("price_inr") or 0)

    try:
        tx_res = (
            supabase.table("payment_transactions")
            .update(
                {
                    "razorpay_payment_id": payment_id,
                    "razorpay_signature": signature,
                    "status": "paid",
                }
            )
            .eq("razorpay_order_id", order_id)
            .eq("user_id", user_id)
            .neq("status", "paid")
            .execute()
        )
        if not tx_res.data:
            supabase.table("payment_transactions").insert(
                {
                    "user_id": user_id,
                    "package_id": package_id,
                    "razorpay_order_id": order_id,
                    "razorpay_payment_id": payment_id,
                    "razorpay_signature": signature,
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

    try:
        supabase.table("wallet_ledger").insert(
            {
                "user_id": user_id,
                "amount": float(total_credits),
                "balance_after": new_total,
                "event_type": "purchase",
                "description": f"{pkg.get('name', 'Credit Pack')} (+{total_credits} Credits)",
                "reference_id": payment_id,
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
    return _fulfill_paid_order(
        supabase=supabase,
        user_id=user_id,
        package_id=req.package_id,
        order_id=req.razorpay_order_id,
        payment_id=req.razorpay_payment_id,
        signature=req.razorpay_signature,
    )


@router.post("/payments/webhook")
async def razorpay_webhook(request: Request):
    """Server-to-server Razorpay webhook for payment.captured / order.paid recovery."""
    if not settings.RAZORPAY_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="Razorpay webhook secret is not configured.")

    raw_body = await request.body()
    signature = request.headers.get("X-Razorpay-Signature", "")
    expected_sig = hmac.new(
        settings.RAZORPAY_WEBHOOK_SECRET.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    if not signature or not hmac.compare_digest(expected_sig, signature):
        raise HTTPException(status_code=400, detail="Invalid webhook signature.")

    payload = json.loads(raw_body.decode("utf-8"))
    event = str(payload.get("event") or "")
    if event not in ("payment.captured", "order.paid"):
        return {"status": "ignored", "event": event}

    payment_entity = payload.get("payload", {}).get("payment", {}).get("entity", {})
    payment_id = str(payment_entity.get("id") or "")
    order_id = str(payment_entity.get("order_id") or "")
    notes = payment_entity.get("notes") or {}
    user_id = str(notes.get("user_id") or "")
    package_id = str(notes.get("package_id") or "")

    if not payment_id or not order_id:
        return {"status": "ignored", "reason": "missing_ids"}

    supabase = get_supabase_client()
    if not user_id or not package_id:
        tx_lookup = (
            supabase.table("payment_transactions")
            .select("user_id,package_id")
            .eq("razorpay_order_id", order_id)
            .limit(1)
            .execute()
        )
        if tx_lookup.data:
            user_id = user_id or str(tx_lookup.data[0].get("user_id") or "")
            package_id = package_id or str(tx_lookup.data[0].get("package_id") or "")

    if not user_id or not package_id:
        return {"status": "ignored", "reason": "unmapped_order"}

    return _fulfill_paid_order(
        supabase=supabase,
        user_id=user_id,
        package_id=package_id,
        order_id=order_id,
        payment_id=payment_id,
        signature=signature,
    )
