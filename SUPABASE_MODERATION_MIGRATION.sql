-- ====================================================================
-- CRAFTAI STUDIO — DYNAMIC MODERATION BLOCKLIST MIGRATION
-- Manage blocked English, Hinglish, and Hindi terms directly in Supabase
-- without redeploying backend code (60s TTL cache in ModerationService).
-- ====================================================================

CREATE TABLE IF NOT EXISTS public.moderation_blocked_terms (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    term TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'abuse',     -- nsfw | abuse | violence | hate | self_harm
    language TEXT NOT NULL DEFAULT 'hinglish',  -- en | hinglish | hi
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Prevent duplicate terms regardless of case
CREATE UNIQUE INDEX IF NOT EXISTS idx_moderation_blocked_terms_lower_unique
    ON public.moderation_blocked_terms (LOWER(TRIM(term)));

CREATE INDEX IF NOT EXISTS idx_moderation_blocked_terms_active
    ON public.moderation_blocked_terms (is_active)
    WHERE is_active = TRUE;

-- Lock down with RLS: only backend service_role can read/modify blocklist
ALTER TABLE public.moderation_blocked_terms ENABLE ROW LEVEL SECURITY;

GRANT ALL ON public.moderation_blocked_terms TO service_role;

-- Seed initial multilingual terms (safe idempotent insert)
INSERT INTO public.moderation_blocked_terms (term, category, language)
VALUES
    ('porn', 'nsfw', 'en'),
    ('nude', 'nsfw', 'en'),
    ('naked', 'nsfw', 'en'),
    ('gore', 'violence', 'en'),
    ('madarchod', 'abuse', 'hinglish'),
    ('behenchod', 'abuse', 'hinglish'),
    ('bhosdike', 'abuse', 'hinglish'),
    ('chutiya', 'abuse', 'hinglish'),
    ('gandu', 'abuse', 'hinglish'),
    ('nangi', 'nsfw', 'hinglish'),
    ('bina kapde', 'nsfw', 'hinglish'),
    ('अश्लील', 'nsfw', 'hi'),
    ('नंगा', 'nsfw', 'hi'),
    ('बलात्कार', 'violence', 'hi'),
    ('हत्या', 'violence', 'hi')
ON CONFLICT DO NOTHING;

NOTIFY pgrst, 'reload schema';
