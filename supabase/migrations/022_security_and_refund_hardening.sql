-- =============================================================================
-- 022_security_and_refund_hardening.sql
-- 1. Fix settle_or_refund_credits so failed generations without a `jobs` row
--    still refund reserved credits via refund_user_credits.
-- 2. Scope storage.objects UPDATE policies to owner = auth.uid().
-- 3. Revoke public EXECUTE on increment_prompt_remix_count.
-- =============================================================================

-- 1. Fix settle_or_refund_credits fallback refund when jobs row does not exist
CREATE OR REPLACE FUNCTION public.settle_or_refund_credits(
    p_user_id UUID,
    p_task_id TEXT,
    p_reserved_amount NUMERIC,
    p_actual_cost NUMERIC,
    p_status TEXT -- 'completed' or 'failed'
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
    v_refund NUMERIC := 0;
    v_updated_rows INTEGER := 0;
    v_refund_res JSONB;
BEGIN
    UPDATE public.jobs
    SET credit_status = CASE WHEN p_status = 'completed' THEN 'settled' ELSE 'refunded' END,
        credits_deducted = CASE WHEN p_status = 'completed' THEN p_actual_cost ELSE 0 END,
        updated_at = NOW()
    WHERE user_id = p_user_id
      AND job_id = p_task_id
      AND COALESCE(credit_status, 'reserved') = 'reserved';

    GET DIAGNOSTICS v_updated_rows = ROW_COUNT;

    IF v_updated_rows = 0 THEN
        -- If generation failed BEFORE a `jobs` row was created, still refund reserved credits idempotently
        IF p_status = 'failed' AND COALESCE(p_reserved_amount, 0) > 0 THEN
            IF NOT EXISTS (
                SELECT 1 FROM public.wallet_ledger
                WHERE user_id = p_user_id AND reference_id = p_task_id AND event_type = 'refund'
            ) THEN
                SELECT public.refund_user_credits(
                    p_user_id,
                    p_reserved_amount,
                    p_task_id,
                    'generation_failed_refund'
                ) INTO v_refund_res;
                RETURN jsonb_build_object(
                    'success', true,
                    'refunded', p_reserved_amount,
                    'fallback_refund', true,
                    'details', v_refund_res
                );
            END IF;
        END IF;
        RETURN jsonb_build_object('success', true, 'already_processed', true, 'refunded', 0);
    END IF;

    IF p_status = 'failed' THEN
        v_refund := GREATEST(0, p_reserved_amount);
    ELSIF p_actual_cost < p_reserved_amount THEN
        v_refund := p_reserved_amount - p_actual_cost;
    END IF;

    IF v_refund > 0 THEN
        PERFORM public.refund_user_credits(
            p_user_id,
            v_refund,
            p_task_id,
            CASE WHEN p_status = 'failed' THEN 'generation_failed_refund' ELSE 'partial_refund' END
        );
    END IF;

    RETURN jsonb_build_object('success', true, 'refunded', v_refund);
END;
$$;

-- 2. Scope storage.objects UPDATE policies to owner = auth.uid()
DROP POLICY IF EXISTS "Authenticated update user_generations" ON storage.objects;
CREATE POLICY "Authenticated update user_generations"
    ON storage.objects
    FOR UPDATE
    TO authenticated
    USING (bucket_id = 'user_generations' AND owner = auth.uid())
    WITH CHECK (bucket_id = 'user_generations' AND owner = auth.uid());

DROP POLICY IF EXISTS "Authenticated update reference-images" ON storage.objects;
CREATE POLICY "Authenticated update reference-images"
    ON storage.objects
    FOR UPDATE
    TO authenticated
    USING (bucket_id = 'reference-images' AND owner = auth.uid())
    WITH CHECK (bucket_id = 'reference-images' AND owner = auth.uid());

-- 3. Restrict increment_prompt_remix_count to service_role only
DO $$
BEGIN
    IF to_regprocedure('public.increment_prompt_remix_count(uuid)') IS NOT NULL THEN
        REVOKE EXECUTE ON FUNCTION public.increment_prompt_remix_count(UUID) FROM PUBLIC, anon, authenticated;
        GRANT EXECUTE ON FUNCTION public.increment_prompt_remix_count(UUID) TO service_role;
    END IF;
END $$;
