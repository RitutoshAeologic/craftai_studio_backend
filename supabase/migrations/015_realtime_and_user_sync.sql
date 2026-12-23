-- ============================================================================
-- Migration 015: Cross-Platform User-Scoped & Explore Realtime Sync
-- Enables Supabase Realtime (postgres_changes) for:
--   - `wallets`, `jobs` (user credits, generation status, account deletion)
--   - `prompt_likes`, `collections`, `collection_items` (user likes & bookmarks)
--   - `explore_prompts` (live like/download/remix counts)
-- ============================================================================

ALTER TABLE public.wallets REPLICA IDENTITY FULL;
ALTER TABLE public.prompt_likes REPLICA IDENTITY FULL;
ALTER TABLE public.collection_items REPLICA IDENTITY FULL;

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'wallets',
        'jobs',
        'explore_prompts',
        'prompt_likes',
        'collections',
        'collection_items'
    ]
    LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_publication_tables
            WHERE pubname = 'supabase_realtime' AND schemaname = 'public' AND tablename = tbl
        ) THEN
            EXECUTE format('ALTER PUBLICATION supabase_realtime ADD TABLE public.%I', tbl);
        END IF;
    END LOOP;
END $$;

-- Fix ambiguous `prompt_id` in ON CONFLICT (user_id, prompt_id) inside toggle_prompt_like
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
    ELSE
        SELECT COALESCE(likes_count, 0) INTO new_count
        FROM public.explore_prompts
        WHERE id = v_prompt_id;
    END IF;

    RETURN COALESCE(new_count, 0);
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;
GRANT EXECUTE ON FUNCTION public.toggle_prompt_like TO anon, authenticated, service_role;
