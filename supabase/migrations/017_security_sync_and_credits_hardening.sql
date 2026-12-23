-- ============================================================================
-- Migration 017: Security, Guest-Mode RLS, RPC Hardening & Credit Parity
-- ============================================================================

-- 1. Fix 5-parameter reserve_user_credits revoke (013 mistakenly revoked 4-arg)
REVOKE ALL ON FUNCTION public.reserve_user_credits(UUID, NUMERIC, TEXT, TEXT, INT)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.reserve_user_credits(UUID, NUMERIC, TEXT, TEXT, INT)
    TO service_role;

-- 2. Restrict increment_prompt_download to authenticated + service_role (no anon writes)
REVOKE EXECUTE ON FUNCTION public.increment_prompt_download(UUID) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.increment_prompt_download(UUID) TO authenticated, service_role;

-- 3. Restore toggle_prompt_like with SET search_path = public, artworks sync, and no anon writes
CREATE OR REPLACE FUNCTION public.toggle_prompt_like(prompt_id UUID, is_liked BOOLEAN)
RETURNS INT AS $$
#variable_conflict use_column
DECLARE
    v_uid UUID := auth.uid();
    v_prompt_id UUID := toggle_prompt_like.prompt_id;
    v_changed BOOLEAN := FALSE;
    new_count INT;
BEGIN
    IF v_uid IS NULL THEN
        SELECT COALESCE(likes_count, 0) INTO new_count
        FROM public.explore_prompts
        WHERE id = v_prompt_id;
        RETURN COALESCE(new_count, 0);
    END IF;

    IF is_liked THEN
        INSERT INTO public.prompt_likes (user_id, prompt_id)
        VALUES (v_uid, v_prompt_id)
        ON CONFLICT (user_id, prompt_id) DO NOTHING;
        v_changed := FOUND;
    ELSE
        DELETE FROM public.prompt_likes
        WHERE user_id = v_uid
          AND prompt_id = v_prompt_id;
        v_changed := FOUND;
    END IF;

    IF v_changed THEN
        UPDATE public.explore_prompts
        SET likes_count = GREATEST(0, COALESCE(likes_count, 0) + (CASE WHEN is_liked THEN 1 ELSE -1 END))
        WHERE id = v_prompt_id
        RETURNING likes_count INTO new_count;

        UPDATE public.artworks
        SET likes_count = COALESCE(new_count, 0)
        WHERE id = v_prompt_id;
    ELSE
        SELECT COALESCE(likes_count, 0) INTO new_count
        FROM public.explore_prompts
        WHERE id = v_prompt_id;
    END IF;

    RETURN COALESCE(new_count, 0);
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public;

REVOKE EXECUTE ON FUNCTION public.toggle_prompt_like(UUID, BOOLEAN) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.toggle_prompt_like(UUID, BOOLEAN) TO authenticated, service_role;

-- 4. Lock down remix_sessions so anon cannot read/write/delete user_id IS NULL rows
REVOKE ALL ON TABLE public.remix_sessions FROM anon;
DROP POLICY IF EXISTS "Users manage own remix_sessions" ON public.remix_sessions;
CREATE POLICY "Users manage own remix_sessions"
    ON public.remix_sessions
    FOR ALL
    TO authenticated
    USING (auth.uid() = user_id)
    WITH CHECK (auth.uid() = user_id);

-- 5. Restrict reference-images storage uploads/updates to authenticated users only
DROP POLICY IF EXISTS "Allow public uploads to reference-images" ON storage.objects;
DROP POLICY IF EXISTS "Allow public updates to reference-images" ON storage.objects;
DROP POLICY IF EXISTS "Authenticated upload reference-images" ON storage.objects;
DROP POLICY IF EXISTS "Authenticated update reference-images" ON storage.objects;
CREATE POLICY "Authenticated upload reference-images"
    ON storage.objects
    FOR INSERT
    TO authenticated
    WITH CHECK (bucket_id = 'reference-images');
CREATE POLICY "Authenticated update reference-images"
    ON storage.objects
    FOR UPDATE
    TO authenticated
    USING (bucket_id = 'reference-images');

-- 6. Include earned_royalty_balance in deduct_user_credits RPC (matching WalletService)
CREATE OR REPLACE FUNCTION public.deduct_user_credits(
    p_user_id UUID,
    p_amount NUMERIC
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_free NUMERIC;
    v_purchased NUMERIC;
    v_royalty NUMERIC;
    v_rem NUMERIC := p_amount;
    v_deduct_free NUMERIC;
    v_deduct_purchased NUMERIC;
BEGIN
    IF p_amount <= 0 THEN
        RETURN TRUE;
    END IF;

    SELECT
        COALESCE(free_daily_balance, 0),
        COALESCE(purchased_balance, 0),
        COALESCE(earned_royalty_balance, 0)
    INTO v_free, v_purchased, v_royalty
    FROM public.wallets
    WHERE user_id = p_user_id
    FOR UPDATE;

    IF NOT FOUND OR (v_free + v_purchased + v_royalty) < p_amount THEN
        RETURN FALSE;
    END IF;

    v_deduct_free := LEAST(v_free, v_rem);
    v_rem := v_rem - v_deduct_free;

    v_deduct_purchased := LEAST(v_purchased, v_rem);
    v_rem := v_rem - v_deduct_purchased;

    UPDATE public.wallets
    SET
        free_daily_balance = v_free - v_deduct_free,
        purchased_balance = v_purchased - v_deduct_purchased,
        earned_royalty_balance = v_royalty - v_rem,
        updated_at = NOW()
    WHERE user_id = p_user_id;

    RETURN TRUE;
END;
$$;
