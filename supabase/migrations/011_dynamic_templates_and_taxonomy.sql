-- ==============================================================================
-- Migration 011: Dynamic Categories, Basic/Pro Templates, Prompt DRM & 100k+ Scale
-- Additive Expand-and-Contract migration (zero breaking changes to live clients)
-- ==============================================================================

CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 1. Additive taxonomy columns on public.categories
ALTER TABLE public.categories
    ADD COLUMN IF NOT EXISTS app_mode TEXT NOT NULL DEFAULT 'pro'
        CHECK (app_mode IN ('pro', 'basic', 'both')),
    ADD COLUMN IF NOT EXISTS cover_image_url TEXT,
    ADD COLUMN IF NOT EXISTS religion_tags TEXT[] NOT NULL DEFAULT '{all}',
    ADD COLUMN IF NOT EXISTS language_codes TEXT[] NOT NULL DEFAULT '{all}';

CREATE INDEX IF NOT EXISTS idx_categories_app_mode_active_sort
    ON public.categories (app_mode, sort_order ASC)
    WHERE is_active = TRUE;

CREATE INDEX IF NOT EXISTS idx_categories_religion_gin
    ON public.categories USING GIN (religion_tags);

-- Seed Basic Mode Theme Styles (idempotent)
INSERT INTO public.categories (id, slug, name, description, icon_name, keywords, sort_order, is_active, app_mode, religion_tags)
VALUES
    ('22222222-0000-0000-0000-000000000001', 'ai-trending', 'AI Trending', 'Popular Basic Mode templates and trending looks', 'auto_awesome', ARRAY['trending', 'popular', 'viral'], 101, TRUE, 'basic', ARRAY['all']),
    ('22222222-0000-0000-0000-000000000002', 'prewedding', 'Prewedding', 'Couple and bridal pre-wedding portrait templates', 'favorite', ARRAY['prewedding', 'couple', 'wedding', 'bridal'], 102, TRUE, 'basic', ARRAY['all']),
    ('22222222-0000-0000-0000-000000000003', 'valentines-day', 'Valentine''s Day', 'Romantic couple portraits and love frames', 'favorite_border', ARRAY['valentine', 'romance', 'love'], 103, TRUE, 'basic', ARRAY['all']),
    ('22222222-0000-0000-0000-000000000004', 'birthdays', 'Birthday''s', 'Birthday wishes, posters, and celebration frames', 'cake', ARRAY['birthday', 'celebration', 'party'], 104, TRUE, 'basic', ARRAY['all']),
    ('22222222-0000-0000-0000-000000000005', 'love', 'Love', 'Devotional, family, and heartfelt portrait templates', 'volunteer_activism', ARRAY['love', 'devotional', 'portrait'], 105, TRUE, 'basic', ARRAY['all'])
ON CONFLICT (slug) DO NOTHING;

-- 2. Dedicated public.app_templates table (curated Basic & Pro variation templates)
CREATE TABLE IF NOT EXISTS public.app_templates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    slug TEXT UNIQUE NOT NULL,
    app_mode TEXT NOT NULL DEFAULT 'basic' CHECK (app_mode IN ('basic', 'pro')),
    category_id TEXT REFERENCES public.categories(id) ON DELETE SET NULL,
    category_slug TEXT NOT NULL DEFAULT 'ai-trending',
    title TEXT NOT NULL,
    tagline TEXT,
    cta_label TEXT NOT NULL DEFAULT 'Create',
    preview_image_url TEXT NOT NULL,
    preview_video_url TEXT,
    reference_image_url TEXT,
    sample_people_urls TEXT[] NOT NULL DEFAULT '{}',
    render_mode TEXT NOT NULL DEFAULT 'ai_generate'
        CHECK (render_mode IN ('local_compose', 'ai_face_swap', 'ai_generate', 'retro_print')),
    scene_prompt TEXT NOT NULL DEFAULT '',
    default_overlay_text TEXT,
    max_photos INT NOT NULL DEFAULT 1,
    face_lock BOOLEAN NOT NULL DEFAULT FALSE,
    credit_cost NUMERIC(10, 2) NOT NULL DEFAULT 20.00,
    choices JSONB NOT NULL DEFAULT '[]'::jsonb,
    religion_tags TEXT[] NOT NULL DEFAULT '{all}',
    language_codes TEXT[] NOT NULL DEFAULT '{all}',
    is_trending BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    sort_order INT NOT NULL DEFAULT 0,
    min_app_version TEXT NOT NULL DEFAULT '1.0.0',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Ensure app_mode exists even if an earlier partial run created app_templates first
ALTER TABLE public.app_templates
    ADD COLUMN IF NOT EXISTS app_mode TEXT NOT NULL DEFAULT 'basic'
        CHECK (app_mode IN ('basic', 'pro'));

-- Updated-at trigger
CREATE OR REPLACE FUNCTION public.trg_touch_app_templates_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := NOW();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_app_templates_updated_at ON public.app_templates;
CREATE TRIGGER trg_app_templates_updated_at
    BEFORE UPDATE ON public.app_templates
    FOR EACH ROW
    EXECUTE FUNCTION public.trg_touch_app_templates_updated_at();

-- 100k+ Scale Indexes
CREATE INDEX IF NOT EXISTS idx_app_templates_app_mode_active_sort
    ON public.app_templates (app_mode, sort_order ASC, id ASC)
    WHERE is_active = TRUE;

CREATE INDEX IF NOT EXISTS idx_app_templates_cat_active_sort
    ON public.app_templates (category_slug, sort_order ASC, id ASC)
    WHERE is_active = TRUE;

CREATE INDEX IF NOT EXISTS idx_app_templates_religion_gin
    ON public.app_templates USING GIN (religion_tags);

CREATE INDEX IF NOT EXISTS idx_app_templates_language_gin
    ON public.app_templates USING GIN (language_codes);

CREATE INDEX IF NOT EXISTS idx_app_templates_title_trgm
    ON public.app_templates USING GIN (title gin_trgm_ops);

-- 3. RLS & Prompt DRM View
-- Keep raw scene_prompt restricted to service_role; expose safe public view without prompts.
ALTER TABLE public.app_templates ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.app_templates FROM anon, authenticated;
GRANT ALL ON public.app_templates TO service_role;

DROP VIEW IF EXISTS public.v_public_templates;
CREATE VIEW public.v_public_templates AS
SELECT
    t.id,
    t.slug,
    t.app_mode,
    t.category_id,
    t.category_slug,
    t.title,
    t.tagline,
    t.cta_label,
    t.preview_image_url,
    t.preview_video_url,
    t.reference_image_url,
    t.sample_people_urls,
    t.render_mode,
    t.default_overlay_text,
    t.max_photos,
    t.face_lock,
    t.credit_cost,
    COALESCE(
        (
            SELECT jsonb_agg(elem - 'prompt')
            FROM jsonb_array_elements(t.choices) AS elem
        ),
        '[]'::jsonb
    ) AS choices,
    t.religion_tags,
    t.language_codes,
    t.is_trending,
    t.sort_order,
    t.min_app_version,
    t.updated_at
FROM public.app_templates t
WHERE t.is_active = TRUE;

GRANT SELECT ON public.v_public_templates TO anon, authenticated, service_role;

-- 4. Seed Starter Basic Mode Templates (idempotent; asset:// fallback until uploaded to templates bucket)
INSERT INTO public.app_templates (
    id, slug, app_mode, category_id, category_slug, title, cta_label,
    preview_image_url, preview_video_url, sample_people_urls,
    render_mode, scene_prompt, default_overlay_text, max_photos, face_lock,
    credit_cost, religion_tags, is_trending, sort_order
) VALUES
(
    '33333333-0000-0000-0000-000000000001',
    'pre-wedding-couple',
    'basic',
    '22222222-0000-0000-0000-000000000002',
    'prewedding',
    'Pre Wedding Couple',
    'Create',
    'asset://assets/images/basic/card_prewedding.jpg',
    NULL,
    ARRAY['asset://assets/images/basic/avatar_1.png', 'asset://assets/images/basic/avatar_2.png'],
    'ai_face_swap',
    'a romantic Indian pre-wedding portrait of a couple, the groom on the left in a cream sherwani and the bride on the right in a red and gold bridal lehenga with heavy gold jewellery and a dupatta over her head, close together, soft warm cinematic light',
    NULL,
    2,
    TRUE,
    20.00,
    ARRAY['all'],
    TRUE,
    1
),
(
    '33333333-0000-0000-0000-000000000002',
    'jai-hanuman',
    'basic',
    '22222222-0000-0000-0000-000000000001',
    'ai-trending',
    'Jai Hanuman',
    'Create',
    'asset://assets/images/basic/card_hanuman.jpg',
    'asset://assets/videos/basic_hanuman.mp4',
    ARRAY['asset://assets/images/basic/avatar_big.png'],
    'local_compose',
    'a devotional portrait in front of a grand golden Lord Hanuman, warm temple light, saffron tones, festive and spiritual',
    'Jai Shree Ram',
    1,
    FALSE,
    0.00,
    ARRAY['hindu', 'all'],
    TRUE,
    2
),
(
    '33333333-0000-0000-0000-000000000003',
    'jai-khatu-shyam',
    'basic',
    '22222222-0000-0000-0000-000000000001',
    'ai-trending',
    'Jai Khatu Shayam',
    'Create',
    'asset://assets/images/basic/card_khatu.jpg',
    NULL,
    ARRAY['asset://assets/images/basic/avatar_big.png'],
    'local_compose',
    'a devotional portrait at the Khatu Shyam temple, flowers and decorated shrine behind, warm festive light',
    NULL,
    1,
    FALSE,
    0.00,
    ARRAY['hindu', 'all'],
    TRUE,
    3
)
ON CONFLICT (slug) DO NOTHING;

-- 5. Scope trending score batch refresh to active/recent rows (avoids 100k+ full-table UPDATE locks)
CREATE OR REPLACE FUNCTION public.refresh_explore_trending_scores()
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
    UPDATE public.explore_prompts
    SET trending_score = public.compute_prompt_trending_score(
        likes_count,
        COALESCE(total_remixes, remixes_count, 0),
        downloads_count,
        created_at
    )
    WHERE (likes_count + COALESCE(downloads_count, 0) + COALESCE(total_remixes, remixes_count, 0)) > 0
      AND created_at > NOW() - INTERVAL '30 days';
END;
$$;

NOTIFY pgrst, 'reload schema';
