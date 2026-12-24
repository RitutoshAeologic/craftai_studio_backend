-- ============================================================================
-- Migration 018: Welcome Credits Dual-Column Sync & Atomic Wallet RPCs
-- Zero-downtime expand-and-contract: adds `welcome_credits_balance` and keeps
-- `free_daily_balance` synchronized via trigger for older mobile builds.
-- ============================================================================

-- 0. Add `welcome_credits_balance` and backfill from `free_daily_balance`
ALTER TABLE public.wallets
    ADD COLUMN IF NOT EXISTS welcome_credits_balance NUMERIC(10, 2) NOT NULL DEFAULT 0.00;

UPDATE public.wallets
SET welcome_credits_balance = COALESCE(free_daily_balance, 0.00)
WHERE welcome_credits_balance = 0 AND COALESCE(free_daily_balance, 0) > 0;

CREATE OR REPLACE FUNCTION public.trg_sync_wallet_welcome_credits()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF COALESCE(NEW.welcome_credits_balance, 0) = 0 AND COALESCE(NEW.free_daily_balance, 0) > 0 THEN
            NEW.welcome_credits_balance := NEW.free_daily_balance;
        ELSE
            NEW.free_daily_balance := COALESCE(NEW.welcome_credits_balance, 0);
        END IF;
    ELSIF TG_OP = 'UPDATE' THEN
        IF NEW.welcome_credits_balance IS DISTINCT FROM OLD.welcome_credits_balance THEN
            NEW.free_daily_balance := COALESCE(NEW.welcome_credits_balance, 0);
        ELSIF NEW.free_daily_balance IS DISTINCT FROM OLD.free_daily_balance THEN
            NEW.welcome_credits_balance := COALESCE(NEW.free_daily_balance, 0);
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_wallets_sync_welcome_credits ON public.wallets;
CREATE TRIGGER trg_wallets_sync_welcome_credits
    BEFORE INSERT OR UPDATE ON public.wallets
    FOR EACH ROW
    EXECUTE FUNCTION public.trg_sync_wallet_welcome_credits();

-- 0b. One-time Welcome Credit Claim Registry (privacy-safe SHA-256 hash only, no PII)
-- Prevents infinite free-credit farming via Delete Account -> Re-signup with same email.
CREATE TABLE IF NOT EXISTS public.welcome_credit_claims (
    email_hash TEXT PRIMARY KEY,
    claimed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.welcome_credit_claims ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.welcome_credit_claims FROM PUBLIC, anon, authenticated;
GRANT ALL ON TABLE public.welcome_credit_claims TO service_role;

CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    initial_credits NUMERIC(10, 2) := 500.00;
    v_email_hash TEXT;
    v_first_claim BOOLEAN := TRUE;
BEGIN
    SELECT (value#>>'{}')::NUMERIC INTO initial_credits
    FROM public.app_settings
    WHERE key = 'signup_credits';

    IF initial_credits IS NULL THEN
        initial_credits := 500.00;
    END IF;

    IF NEW.email IS NOT NULL AND length(trim(NEW.email)) > 0 THEN
        v_email_hash := encode(sha256(convert_to(lower(trim(NEW.email)), 'UTF8')), 'hex');
        INSERT INTO public.welcome_credit_claims (email_hash)
        VALUES (v_email_hash)
        ON CONFLICT (email_hash) DO NOTHING;
        v_first_claim := FOUND;
    END IF;

    IF NOT v_first_claim THEN
        initial_credits := 0.00;
    END IF;

    INSERT INTO public.wallets (user_id, welcome_credits_balance, free_daily_balance, purchased_balance)
    VALUES (NEW.id, initial_credits, initial_credits, 0.00)
    ON CONFLICT (user_id) DO NOTHING;

    RETURN NEW;
END;
$$;

-- 1. Drop old 2-arg and 4-arg deduct_user_credits so signature is unambiguous
DROP FUNCTION IF EXISTS public.deduct_user_credits(UUID, NUMERIC);
DROP FUNCTION IF EXISTS public.deduct_user_credits(UUID, NUMERIC, TEXT, TEXT);

CREATE OR REPLACE FUNCTION public.deduct_user_credits(
    p_user_id UUID,
    p_amount NUMERIC,
    p_task_id TEXT DEFAULT NULL,
    p_reason TEXT DEFAULT 'generation'
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_welcome NUMERIC;
    v_purch NUMERIC;
    v_royalty NUMERIC;
    v_total NUMERIC;
    v_rem NUMERIC := GREATEST(0, COALESCE(p_amount, 0));
    v_d_welcome NUMERIC;
    v_d_purch NUMERIC;
    v_d_royalty NUMERIC;
BEGIN
    IF p_user_id IS NULL OR p_user_id = '00000000-0000-0000-0000-000000000000'::uuid THEN
        RETURN jsonb_build_object('success', TRUE, 'deducted', p_amount, 'remaining_balance', 500.0, 'is_dev', TRUE);
    END IF;

    IF v_rem = 0 THEN
        SELECT COALESCE(welcome_credits_balance, free_daily_balance, 0) + COALESCE(purchased_balance, 0) + COALESCE(earned_royalty_balance, 0)
        INTO v_total
        FROM public.wallets
        WHERE user_id = p_user_id;
        RETURN jsonb_build_object('success', TRUE, 'deducted', 0, 'remaining_balance', COALESCE(v_total, 0));
    END IF;

    SELECT
        COALESCE(welcome_credits_balance, free_daily_balance, 0),
        COALESCE(purchased_balance, 0),
        COALESCE(earned_royalty_balance, 0)
    INTO v_welcome, v_purch, v_royalty
    FROM public.wallets
    WHERE user_id = p_user_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RETURN jsonb_build_object('success', FALSE, 'error', 'Wallet not found', 'current_balance', 0);
    END IF;

    v_total := v_welcome + v_purch + v_royalty;
    IF v_total < v_rem THEN
        RETURN jsonb_build_object('success', FALSE, 'error', 'Insufficient credits', 'current_balance', v_total);
    END IF;

    v_d_welcome := LEAST(v_welcome, v_rem);
    v_rem := v_rem - v_d_welcome;

    v_d_purch := LEAST(v_purch, v_rem);
    v_rem := v_rem - v_d_purch;

    v_d_royalty := LEAST(v_royalty, v_rem);

    UPDATE public.wallets
    SET
        welcome_credits_balance = v_welcome - v_d_welcome,
        free_daily_balance = v_welcome - v_d_welcome,
        purchased_balance = v_purch - v_d_purch,
        earned_royalty_balance = v_royalty - v_d_royalty,
        updated_at = NOW()
    WHERE user_id = p_user_id;

    RETURN jsonb_build_object(
        'success', TRUE,
        'deducted', p_amount,
        'remaining_balance', v_total - p_amount
    );
END;
$$;

REVOKE ALL ON FUNCTION public.deduct_user_credits(UUID, NUMERIC, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.deduct_user_credits(UUID, NUMERIC, TEXT, TEXT) TO service_role;

-- 2. Include earned_royalty_balance in reserve_user_credits (matching WalletService.get_balance)
DROP FUNCTION IF EXISTS public.reserve_user_credits(UUID, NUMERIC, TEXT, TEXT, INT);
CREATE OR REPLACE FUNCTION public.reserve_user_credits(
    p_user_id UUID,
    p_amount NUMERIC,
    p_task_id TEXT,
    p_idempotency_key TEXT DEFAULT NULL,
    p_ttl_seconds INT DEFAULT 300
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_welcome NUMERIC;
    v_purch NUMERIC;
    v_royalty NUMERIC;
    v_total NUMERIC;
    v_rem NUMERIC := GREATEST(0, COALESCE(p_amount, 0));
    v_d_welcome NUMERIC;
    v_d_purch NUMERIC;
    v_d_royalty NUMERIC;
    v_existing_job RECORD;
BEGIN
    IF p_user_id IS NULL OR p_user_id = '00000000-0000-0000-0000-000000000000'::uuid THEN
        RETURN jsonb_build_object('success', TRUE, 'idempotent_hit', FALSE, 'reserved', 0, 'is_dev', TRUE, 'remaining_balance', 500.0);
    END IF;

    IF p_idempotency_key IS NOT NULL AND length(trim(p_idempotency_key)) > 0 THEN
        SELECT id, estimated_cost, credit_status INTO v_existing_job
        FROM public.jobs
        WHERE user_id = p_user_id AND idempotency_key = p_idempotency_key
        LIMIT 1;
        IF FOUND THEN
            RETURN jsonb_build_object(
                'success', TRUE,
                'idempotent_hit', TRUE,
                'reserved', COALESCE(v_existing_job.estimated_cost, p_amount),
                'job_id', v_existing_job.id
            );
        END IF;
    END IF;

    SELECT
        COALESCE(welcome_credits_balance, free_daily_balance, 0),
        COALESCE(purchased_balance, 0),
        COALESCE(earned_royalty_balance, 0)
    INTO v_welcome, v_purch, v_royalty
    FROM public.wallets
    WHERE user_id = p_user_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RETURN jsonb_build_object('success', FALSE, 'error', 'Wallet not found');
    END IF;

    v_total := v_welcome + v_purch + v_royalty;
    IF v_total < v_rem THEN
        RETURN jsonb_build_object('success', FALSE, 'error', 'Insufficient credits', 'current_balance', v_total);
    END IF;

    v_d_welcome := LEAST(v_welcome, v_rem);
    v_rem := v_rem - v_d_welcome;

    v_d_purch := LEAST(v_purch, v_rem);
    v_rem := v_rem - v_d_purch;

    v_d_royalty := LEAST(v_royalty, v_rem);

    UPDATE public.wallets
    SET
        welcome_credits_balance = v_welcome - v_d_welcome,
        free_daily_balance = v_welcome - v_d_welcome,
        purchased_balance = v_purch - v_d_purch,
        earned_royalty_balance = v_royalty - v_d_royalty,
        updated_at = NOW()
    WHERE user_id = p_user_id;

    RETURN jsonb_build_object(
        'success', TRUE,
        'idempotent_hit', FALSE,
        'reserved', p_amount,
        'remaining_balance', v_total - p_amount,
        'reserved_until', (NOW() + make_interval(secs => p_ttl_seconds))
    );
END;
$$;

REVOKE ALL ON FUNCTION public.reserve_user_credits(UUID, NUMERIC, TEXT, TEXT, INT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.reserve_user_credits(UUID, NUMERIC, TEXT, TEXT, INT) TO service_role;

-- 3. Atomic purchased_balance top-up / refund RPC (prevents lost-update race with concurrent generations)
DROP FUNCTION IF EXISTS public.credit_purchased_balance(UUID, NUMERIC);
CREATE OR REPLACE FUNCTION public.credit_purchased_balance(
    p_user_id UUID,
    p_amount NUMERIC
)
RETURNS NUMERIC
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_welcome NUMERIC;
    v_purch NUMERIC;
    v_royalty NUMERIC;
    v_new_purch NUMERIC;
    v_new_total NUMERIC;
BEGIN
    SELECT
        COALESCE(welcome_credits_balance, free_daily_balance, 0),
        COALESCE(purchased_balance, 0),
        COALESCE(earned_royalty_balance, 0)
    INTO v_welcome, v_purch, v_royalty
    FROM public.wallets
    WHERE user_id = p_user_id
    FOR UPDATE;

    IF NOT FOUND THEN
        v_new_purch := GREATEST(0, COALESCE(p_amount, 0));
        INSERT INTO public.wallets (user_id, purchased_balance, earned_royalty_balance, welcome_credits_balance, free_daily_balance)
        VALUES (p_user_id, v_new_purch, 0.0, 0.0, 0.0);
        RETURN v_new_purch;
    END IF;

    v_new_purch := GREATEST(0, v_purch + COALESCE(p_amount, 0));
    v_new_total := v_welcome + v_new_purch + v_royalty;

    UPDATE public.wallets
    SET
        purchased_balance = v_new_purch,
        updated_at = NOW()
    WHERE user_id = p_user_id;

    RETURN v_new_total;
END;
$$;

REVOKE ALL ON FUNCTION public.credit_purchased_balance(UUID, NUMERIC) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.credit_purchased_balance(UUID, NUMERIC) TO service_role;
