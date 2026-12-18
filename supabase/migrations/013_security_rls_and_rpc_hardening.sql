-- ============================================================================
-- MIGRATION 013: SECURITY HARDENING (RPC PRIVILEGES & ARTWORKS RLS)
-- ============================================================================

-- 1. Lock down wallet/royalty SECURITY DEFINER RPCs so only backend service_role
--    can execute them (prevents clients from minting credits via PostgREST).
REVOKE ALL ON FUNCTION public.deduct_user_credits(UUID, NUMERIC, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.deduct_user_credits(UUID, NUMERIC, TEXT, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.refund_user_credits(UUID, NUMERIC, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.refund_user_credits(UUID, NUMERIC, TEXT, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.reserve_user_credits(UUID, NUMERIC, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.reserve_user_credits(UUID, NUMERIC, TEXT, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.settle_or_refund_credits(UUID, TEXT, NUMERIC, NUMERIC, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.settle_or_refund_credits(UUID, TEXT, NUMERIC, NUMERIC, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.reap_stale_reserved_jobs() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.reap_stale_reserved_jobs() TO service_role;

REVOKE ALL ON FUNCTION public.increment_creator_royalty(UUID, NUMERIC, UUID, UUID) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.increment_creator_royalty(UUID, NUMERIC, UUID, UUID) TO service_role;

-- 2. Fix artworks RLS so anon cannot insert arbitrary rows and users cannot hijack NULL user_id rows.
DROP POLICY IF EXISTS "Anyone can insert artworks" ON public.artworks;
CREATE POLICY "Authenticated users insert own artworks" ON public.artworks
    FOR INSERT TO authenticated
    WITH CHECK ((SELECT auth.uid()) = user_id);

DROP POLICY IF EXISTS "Users can update own artworks" ON public.artworks;
CREATE POLICY "Users can update own artworks" ON public.artworks
    FOR UPDATE TO authenticated
    USING ((SELECT auth.uid()) = user_id);

DROP POLICY IF EXISTS "Users can delete own artworks" ON public.artworks;
CREATE POLICY "Users can delete own artworks" ON public.artworks
    FOR DELETE TO authenticated
    USING ((SELECT auth.uid()) = user_id);

REVOKE INSERT, UPDATE, DELETE ON public.artworks FROM anon;
GRANT SELECT ON public.artworks TO anon;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.artworks TO authenticated;
GRANT ALL ON public.artworks TO service_role;

-- 3. Restrict financial audit tables to read-only for authenticated users.
REVOKE INSERT, UPDATE, DELETE ON public.payment_transactions FROM anon, authenticated;
GRANT SELECT ON public.payment_transactions TO authenticated;

REVOKE INSERT, UPDATE, DELETE ON public.wallet_ledger FROM anon, authenticated;
GRANT SELECT ON public.wallet_ledger TO authenticated;

-- 4. Index missing foreign key on royalty_transactions(buyer_user_id).
CREATE INDEX IF NOT EXISTS idx_royalty_buyer_id
    ON public.royalty_transactions (buyer_user_id, created_at DESC);
