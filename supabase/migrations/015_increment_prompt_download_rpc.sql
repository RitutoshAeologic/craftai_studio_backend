-- ============================================================================
-- 015: Download Counter Column & Atomic RPC for explore_prompts
-- ============================================================================

ALTER TABLE public.explore_prompts
    ADD COLUMN IF NOT EXISTS downloads_count INT NOT NULL DEFAULT 0;

CREATE OR REPLACE FUNCTION public.increment_prompt_download(prompt_id UUID)
RETURNS INT AS $$
DECLARE
    new_count INT;
BEGIN
    UPDATE public.explore_prompts
    SET downloads_count = COALESCE(downloads_count, 0) + 1
    WHERE id = increment_prompt_download.prompt_id
    RETURNING downloads_count INTO new_count;

    RETURN COALESCE(new_count, 0);
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public;

GRANT EXECUTE ON FUNCTION public.increment_prompt_download(UUID) TO anon, authenticated, service_role;
