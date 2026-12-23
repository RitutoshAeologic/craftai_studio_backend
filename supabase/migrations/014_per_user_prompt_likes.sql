-- ============================================================================
-- 014: Per-User Prompt Likes (Idempotent & Atomic Like Persistence)
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.prompt_likes (
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    prompt_id UUID NOT NULL REFERENCES public.explore_prompts(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, prompt_id)
);

CREATE INDEX IF NOT EXISTS idx_prompt_likes_prompt_id ON public.prompt_likes(prompt_id);
CREATE INDEX IF NOT EXISTS idx_prompt_likes_user_id ON public.prompt_likes(user_id);

ALTER TABLE public.prompt_likes ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Users can view own prompt likes" ON public.prompt_likes;
CREATE POLICY "Users can view own prompt likes" ON public.prompt_likes
    FOR SELECT USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "Users can insert own prompt likes" ON public.prompt_likes;
CREATE POLICY "Users can insert own prompt likes" ON public.prompt_likes
    FOR INSERT WITH CHECK (auth.uid() = user_id);

DROP POLICY IF EXISTS "Users can delete own prompt likes" ON public.prompt_likes;
CREATE POLICY "Users can delete own prompt likes" ON public.prompt_likes
    FOR DELETE USING (auth.uid() = user_id);

GRANT SELECT, INSERT, DELETE ON public.prompt_likes TO authenticated;
GRANT ALL ON public.prompt_likes TO service_role;

-- Atomic & idempotent per-user like toggle RPC.
-- Keeps the exact (prompt_id UUID, is_liked BOOLEAN) signature so existing
-- clients work seamlessly, while persisting per-user state in prompt_likes
-- and preventing duplicate increments/decrements.
CREATE OR REPLACE FUNCTION public.toggle_prompt_like(prompt_id UUID, is_liked BOOLEAN)
RETURNS INT AS $$
#variable_conflict use_column
DECLARE
    v_uid UUID := auth.uid();
    v_changed BOOLEAN := FALSE;
    new_count INT;
BEGIN
    IF v_uid IS NULL THEN
        SELECT COALESCE(likes_count, 0) INTO new_count
        FROM public.explore_prompts
        WHERE id = toggle_prompt_like.prompt_id;
        RETURN COALESCE(new_count, 0);
    END IF;

    IF is_liked THEN
        INSERT INTO public.prompt_likes (user_id, prompt_id)
        VALUES (v_uid, toggle_prompt_like.prompt_id)
        ON CONFLICT (user_id, prompt_id) DO NOTHING;
        v_changed := FOUND;
    ELSE
        DELETE FROM public.prompt_likes
        WHERE user_id = v_uid
          AND prompt_id = toggle_prompt_like.prompt_id;
        v_changed := FOUND;
    END IF;

    IF v_changed THEN
        UPDATE public.explore_prompts
        SET likes_count = GREATEST(0, COALESCE(likes_count, 0) + (CASE WHEN is_liked THEN 1 ELSE -1 END))
        WHERE id = toggle_prompt_like.prompt_id
        RETURNING likes_count INTO new_count;

        UPDATE public.artworks
        SET likes_count = GREATEST(0, COALESCE(likes_count, 0) + (CASE WHEN is_liked THEN 1 ELSE -1 END))
        WHERE id = toggle_prompt_like.prompt_id::text;
    ELSE
        SELECT COALESCE(likes_count, 0) INTO new_count
        FROM public.explore_prompts
        WHERE id = toggle_prompt_like.prompt_id;
    END IF;

    RETURN COALESCE(new_count, 0);
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public;

GRANT EXECUTE ON FUNCTION public.toggle_prompt_like(UUID, BOOLEAN) TO authenticated, service_role;
