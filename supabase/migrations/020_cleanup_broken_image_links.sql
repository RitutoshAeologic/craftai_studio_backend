-- =============================================================================
-- 020_cleanup_broken_image_links.sql
-- Remove legacy/broken non-persisted image URLs (gen.pollinations.ai, data:image/,
-- blob:, /api/v1/media/) from user library jobs, artworks, and collections so
-- cross-device sync only serves durable cloud-persisted assets.
-- =============================================================================

BEGIN;

-- 1. Clean broken/ephemeral rows from public.jobs
DELETE FROM public.jobs
WHERE
    COALESCE(NULLIF(preview_image_url, ''), NULLIF(preview_url, ''), NULLIF(master_image_url, '')) IS NULL
    OR COALESCE(preview_image_url, '') ~* '(gen\.pollinations\.ai|pollinations\.ai/|^data:image/|^blob:|^/api/v1/media/)'
    OR COALESCE(preview_url, '') ~* '(gen\.pollinations\.ai|pollinations\.ai/|^data:image/|^blob:|^/api/v1/media/)'
    OR COALESCE(master_image_url, '') ~* '(gen\.pollinations\.ai|pollinations\.ai/|^data:image/|^blob:|^/api/v1/media/)';

-- 2. Clean broken/ephemeral rows from public.artworks (if present)
DO $$
BEGIN
    IF to_regclass('public.artworks') IS NOT NULL THEN
        DELETE FROM public.artworks
        WHERE image_url IS NULL
           OR image_url = ''
           OR image_url ~* '(gen\.pollinations\.ai|pollinations\.ai/|^data:image/|^blob:|^/api/v1/media/)';
    END IF;
END $$;

-- 3. Clean broken/ephemeral rows from public.collection_items & null broken covers
DO $$
BEGIN
    IF to_regclass('public.collection_items') IS NOT NULL THEN
        DELETE FROM public.collection_items
        WHERE image_url IS NULL
           OR image_url = ''
           OR image_url ~* '(gen\.pollinations\.ai|pollinations\.ai/|^data:image/|^blob:|^/api/v1/media/)';
    END IF;

    IF to_regclass('public.collections') IS NOT NULL THEN
        UPDATE public.collections
        SET cover_image_url = NULL
        WHERE cover_image_url ~* '(gen\.pollinations\.ai|pollinations\.ai/|^data:image/|^blob:|^/api/v1/media/)';
    END IF;
END $$;

COMMIT;
