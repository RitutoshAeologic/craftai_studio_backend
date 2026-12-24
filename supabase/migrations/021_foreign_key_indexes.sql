-- =============================================================================
-- 021_foreign_key_indexes.sql
-- Add covering B-tree indexes for unindexed foreign keys flagged by
-- Supabase Performance Advisor to speed up JOINs and cascading DELETEs.
-- =============================================================================

CREATE INDEX IF NOT EXISTS idx_ai_models_provider_key
    ON public.ai_models (provider_key);

CREATE INDEX IF NOT EXISTS idx_app_templates_category_id
    ON public.app_templates (category_id);

CREATE INDEX IF NOT EXISTS idx_characters_user_id
    ON public.characters (user_id);

CREATE INDEX IF NOT EXISTS idx_explore_prompts_author_id
    ON public.explore_prompts (author_id);

CREATE INDEX IF NOT EXISTS idx_explore_prompts_category_id
    ON public.explore_prompts (category_id);

CREATE INDEX IF NOT EXISTS idx_jobs_remixed_from_prompt_id
    ON public.jobs (remixed_from_prompt_id);

CREATE INDEX IF NOT EXISTS idx_royalty_transactions_buyer_user_id
    ON public.royalty_transactions (buyer_user_id);

CREATE INDEX IF NOT EXISTS idx_royalty_transactions_creator_user_id
    ON public.royalty_transactions (creator_user_id);

CREATE INDEX IF NOT EXISTS idx_royalty_transactions_prompt_id
    ON public.royalty_transactions (prompt_id);
