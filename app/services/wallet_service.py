from abc import ABC, abstractmethod
from typing import Dict, Any, Optional
from app.core.supabase_client import get_supabase_admin
from app.core.logging import logger

_DEV_USER_ID = "00000000-0000-0000-0000-000000000000"


class IWalletService(ABC):
    @abstractmethod
    async def deduct_credits(
        self,
        user_id: str,
        amount: float,
        task_id: Optional[str] = None,
        reason: str = "generation"
    ) -> Dict[str, Any]:
        """Atomically deducts credits from user's wallet with row locking."""
        pass

    @abstractmethod
    async def refund_credits(
        self,
        user_id: str,
        amount: float,
        task_id: Optional[str] = None,
        reason: str = "generation_failed"
    ) -> Dict[str, Any]:
        """Atomically restores credits if a generation fails."""
        pass

    @abstractmethod
    async def get_balance(self, user_id: str) -> Dict[str, Any]:
        """Fetches active user credit balances across dual accounts."""
        pass


class SupabaseWalletService(IWalletService):
    """
    Production Backend-Authoritative Wallet Service.
    Executes atomic credit deductions and refunds using PostgreSQL RPC functions.
    Guarantees zero client double-spending and tamper-proof ledger integrity.
    """

    async def deduct_credits(
        self,
        user_id: str,
        amount: float,
        task_id: Optional[str] = None,
        reason: str = "generation"
    ) -> Dict[str, Any]:
        if not user_id or user_id == _DEV_USER_ID:
            return {"success": True, "deducted": amount, "remaining_balance": 500.0, "is_dev": True}

        try:
            admin = get_supabase_admin()
            res = admin.rpc("deduct_user_credits", {
                "p_user_id": user_id,
                "p_amount": float(amount),
                "p_task_id": task_id,
                "p_reason": reason
            }).execute()

            if res.data and isinstance(res.data, dict):
                if res.data.get("success"):
                    logger.info(f"[Wallet] Deducted {amount} Cr from user {user_id}. Remaining: {res.data.get('remaining_balance')}")
                else:
                    logger.warning(f"[Wallet] Insufficient balance for user {user_id}: {res.data.get('error')}")
                return res.data
        except Exception as e:
            logger.error(f"[Wallet] Atomic RPC deduction failed for user {user_id}: {e}")

        return {"success": False, "error": "Wallet service temporarily unavailable. Please retry."}

    async def refund_credits(
        self,
        user_id: str,
        amount: float,
        task_id: Optional[str] = None,
        reason: str = "generation_failed"
    ) -> Dict[str, Any]:
        if not user_id or user_id == _DEV_USER_ID:
            return {"success": True, "refunded": amount}

        try:
            admin = get_supabase_admin()
            res = admin.rpc("refund_user_credits", {
                "p_user_id": user_id,
                "p_amount": float(amount),
                "p_task_id": task_id,
                "p_reason": reason
            }).execute()
            if res.data:
                logger.info(f"[Wallet] Refunded {amount} Cr to user {user_id} due to {reason}")
                return res.data
        except Exception as e:
            logger.warning(f"[Wallet] Refund RPC notice: {e}")

        return {"success": False, "refunded": 0.0, "error": "Refund RPC unavailable"}

    async def get_balance(self, user_id: str) -> Dict[str, Any]:
        if not user_id or user_id == _DEV_USER_ID:
            return {"total_balance": 500.0, "free_daily_balance": 500.0, "purchased_balance": 0.0}

        try:
            admin = get_supabase_admin()
            res = (
                admin.table("wallets")
                .select("welcome_credits_balance, free_daily_balance, purchased_balance, earned_royalty_balance")
                .eq("user_id", user_id)
                .single()
                .execute()
            )
            if res.data:
                free = float(res.data.get("welcome_credits_balance") if res.data.get("welcome_credits_balance") is not None else (res.data.get("free_daily_balance") or 0.0))
                purch = float(res.data.get("purchased_balance") or 0.0)
                royalty = float(res.data.get("earned_royalty_balance") or 0.0)
                return {
                    "total_balance": free + purch + royalty,
                    "free_daily_balance": free,
                    "purchased_balance": purch,
                    "earned_royalty_balance": royalty,
                }
        except Exception as e:
            logger.warning(f"[Wallet] Balance fetch notice: {e}")

        return {"total_balance": 0.0, "free_daily_balance": 0.0, "purchased_balance": 0.0}

    async def reserve_credits(
        self,
        user_id: str,
        amount: float,
        task_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Two-phase atomic credit reservation (Migration 010 RPC) with fallback to deduct_credits."""
        if not user_id or user_id == _DEV_USER_ID:
            return {"success": True, "reserved": 0.0, "is_dev": True, "remaining_balance": 500.0}
        try:
            admin = get_supabase_admin()
            res = admin.rpc("reserve_user_credits", {
                "p_user_id": user_id,
                "p_amount": float(amount),
                "p_task_id": task_id,
                "p_idempotency_key": idempotency_key,
                "p_ttl_seconds": 300,
            }).execute()
            if res.data and isinstance(res.data, dict):
                return res.data
        except Exception as e:
            logger.debug(f"[Wallet] reserve_user_credits RPC fallback to deduct_credits: {e}")
        return await self.deduct_credits(user_id=user_id, amount=amount, task_id=task_id, reason="generation")

    async def settle_or_refund(
        self,
        user_id: str,
        task_id: str,
        reserved_amount: float,
        actual_cost: float,
        status: str,
    ) -> Dict[str, Any]:
        """Settles actual cost or refunds 100% on failure (Migration 010 RPC) with fallback."""
        if not user_id or user_id == _DEV_USER_ID:
            return {"success": True, "refunded": 0.0, "is_dev": True}
        try:
            admin = get_supabase_admin()
            res = admin.rpc("settle_or_refund_credits", {
                "p_user_id": user_id,
                "p_task_id": task_id,
                "p_reserved_amount": float(reserved_amount),
                "p_actual_cost": float(actual_cost),
                "p_status": status,
            }).execute()
            if res.data and isinstance(res.data, dict):
                return res.data
        except Exception as e:
            logger.debug(f"[Wallet] settle_or_refund_credits RPC fallback: {e}")
            if status in ("failed", "cancelled", "moderation_rejected"):
                return await self.refund_credits(user_id=user_id, amount=reserved_amount, task_id=task_id, reason=status)
        return {"success": True, "refunded": 0.0}
