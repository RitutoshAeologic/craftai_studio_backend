-- ============================================================================
-- SOURCE: 001_initial_schema.sql
-- ============================================================================
-- ====================================================================
-- CRAFTAI STUDIO — PRODUCTION DATABASE SCHEMA & RLS POLICIES (SUPABASE)
-- ====================================================================

CREATE EXTENSION IF NOT EXISTS vector;

-- 1. Wallets Table (Dual-Balance Ledger)
CREATE TABLE IF NOT EXISTS public.wallets (
    user_id UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    purchased_balance NUMERIC(10, 2) NOT NULL DEFAULT 0.00 CHECK (purchased_balance >= 0),
    earned_royalty_balance NUMERIC(10, 2) NOT NULL DEFAULT 0.00 CHECK (earned_royalty_balance >= 0),
    free_daily_balance NUMERIC(10, 2) NOT NULL DEFAULT 5.00 CHECK (free_daily_balance >= 0),
    total_generations INT NOT NULL DEFAULT 0,
    total_royalties_earned NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.wallets ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users can view own wallet" ON public.wallets;
CREATE POLICY "Users can view own wallet" ON public.wallets
    FOR SELECT USING (auth.uid() = user_id);

-- 2. Consistent Characters Table (InstantID Face Lock)
CREATE TABLE IF NOT EXISTS public.characters (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    gender TEXT,
    reference_photo_urls TEXT[] NOT NULL,
    face_embedding vector(512),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.characters ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users manage own characters" ON public.characters;
CREATE POLICY "Users manage own characters" ON public.characters
    FOR ALL USING (auth.uid() = user_id);

-- 3. Explore Prompts Marketplace Table (pgvector Semantic Search)
CREATE TABLE IF NOT EXISTS public.explore_prompts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    author_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    preview_url TEXT NOT NULL,
    master_url TEXT NOT NULL,
    category TEXT NOT NULL,
    masked_prompt_summary TEXT NOT NULL,
    prompt_cipher TEXT NOT NULL,
    cipher_iv TEXT NOT NULL,
    prompt_template TEXT NOT NULL,
    template_variables JSONB NOT NULL DEFAULT '[]'::jsonb,
    model_used TEXT NOT NULL DEFAULT 'flux_schnell',
    aspect_ratio TEXT NOT NULL DEFAULT '9:16',
    base_remix_fee NUMERIC(10, 2) NOT NULL DEFAULT 4.00,
    author_royalty_cut NUMERIC(10, 2) NOT NULL DEFAULT 1.60,
    total_remixes INT NOT NULL DEFAULT 0,
    likes_count INT NOT NULL DEFAULT 0,
    prompt_embedding vector(768),
    is_marketplace_public BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_explore_prompts_vector ON public.explore_prompts
USING ivfflat (prompt_embedding vector_cosine_ops) WITH (lists = 100);

ALTER TABLE public.explore_prompts ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public prompts viewable by all" ON public.explore_prompts;
CREATE POLICY "Public prompts viewable by all" ON public.explore_prompts
    FOR SELECT USING (is_marketplace_public = TRUE);

-- 4. Jobs Table (Generation & Pay-to-Download Licensing)
CREATE TABLE IF NOT EXISTS public.jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    type TEXT NOT NULL DEFAULT 'IMAGE_GEN',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    model_used TEXT NOT NULL,
    tokens_analyzed INT NOT NULL DEFAULT 0,
    credits_deducted NUMERIC(10, 2) NOT NULL,
    preview_image_url TEXT,
    master_image_url TEXT,
    is_download_unlocked BOOLEAN NOT NULL DEFAULT FALSE,
    download_unlocked_at TIMESTAMPTZ,
    download_cost NUMERIC(10, 2) NOT NULL DEFAULT 2.00,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.jobs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users view own jobs" ON public.jobs;
CREATE POLICY "Users view own jobs" ON public.jobs
    FOR SELECT USING (auth.uid() = user_id);

-- 5. Royalty Transactions Table (Financial Audit Trail)
CREATE TABLE IF NOT EXISTS public.royalty_transactions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    buyer_user_id UUID NOT NULL REFERENCES auth.users(id),
    creator_user_id UUID NOT NULL REFERENCES auth.users(id),
    prompt_id UUID NOT NULL REFERENCES public.explore_prompts(id),
    total_fee_charged NUMERIC(10, 2) NOT NULL,
    creator_royalty_credited NUMERIC(10, 2) NOT NULL,
    platform_fee_retained NUMERIC(10, 2) NOT NULL,
    funded_from TEXT NOT NULL DEFAULT 'purchased_balance',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.royalty_transactions ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users view relevant royalty logs" ON public.royalty_transactions;
CREATE POLICY "Users view relevant royalty logs" ON public.royalty_transactions
    FOR SELECT USING (auth.uid() = buyer_user_id OR auth.uid() = creator_user_id);

-- ============================================================================
-- SOURCE: 002_production_scale_schema.sql
-- ============================================================================
-- ====================================================================
-- CRAFTAI STUDIO — PRODUCTION DATABASE SCHEMA & REMOTE CONTROL SYSTEM
-- Aligned with rules.md, prod.md, and craftai_studio_platform_flow_and_architecture.md
-- ====================================================================

-- 0. Platform Settings & Remote Control Panel (Configurable anytime without app rebuilds)
CREATE TABLE IF NOT EXISTS public.app_settings (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    description TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Seed initial settings: 500 Dev Credits + Royalty Disabled for Dev
INSERT INTO public.app_settings (key, value, description)
VALUES
    ('signup_credits', '500.00'::jsonb, 'Default credits awarded to new users on signup (Dev: 500, Prod: 5)'),
    ('royalty_config', '{"is_enabled": false, "royalty_percentage": 40.00, "min_payout_usd": 25.00}'::jsonb, 'Creator royalty feature flag and split config'),
    ('download_cost', '2.00'::jsonb, 'Flat 4K master export fee in credits (Rule 1)'),
    ('tier_prices', '{"flux": 2.00, "gemini": 3.00, "chatgpt": 3.00}'::jsonb, 'Uniform tier pricing brackets (Rule 3)')
ON CONFLICT (key) DO UPDATE 
SET value = EXCLUDED.value, updated_at = NOW();

ALTER TABLE public.app_settings ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public read app settings" ON public.app_settings;
CREATE POLICY "Public read app settings" ON public.app_settings FOR SELECT USING (true);

-- 1. Wallets Table (Dual-Balance Ledger)
CREATE TABLE IF NOT EXISTS public.wallets (
    user_id UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    purchased_balance NUMERIC(10, 2) NOT NULL DEFAULT 0.00 CHECK (purchased_balance >= 0),
    earned_royalty_balance NUMERIC(10, 2) NOT NULL DEFAULT 0.00 CHECK (earned_royalty_balance >= 0),
    free_daily_balance NUMERIC(10, 2) NOT NULL DEFAULT 500.00 CHECK (free_daily_balance >= 0),
    total_generations INT NOT NULL DEFAULT 0,
    total_royalties_earned NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.wallets ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users can view own wallet" ON public.wallets;
CREATE POLICY "Users can view own wallet" ON public.wallets FOR SELECT USING (auth.uid() = user_id);

-- 2. Consistent Characters Table (InstantID Face Lock)
CREATE TABLE IF NOT EXISTS public.characters (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    gender TEXT,
    reference_photo_urls TEXT[] NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.characters ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users manage own characters" ON public.characters;
CREATE POLICY "Users manage own characters" ON public.characters FOR ALL USING (auth.uid() = user_id);

-- 3. Explore Prompts Marketplace Table
CREATE TABLE IF NOT EXISTS public.explore_prompts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    author_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    author_handle TEXT NOT NULL DEFAULT '@creator',
    title TEXT NOT NULL,
    preview_url TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'Photorealism',
    masked_prompt_summary TEXT NOT NULL,
    prompt_cipher TEXT,
    cipher_iv TEXT,
    model_used TEXT NOT NULL DEFAULT 'flux',
    aspect_ratio TEXT NOT NULL DEFAULT '1:1',
    base_remix_fee NUMERIC(10, 2) NOT NULL DEFAULT 4.00,
    author_royalty_cut NUMERIC(10, 2) NOT NULL DEFAULT 1.60,
    total_remixes INT NOT NULL DEFAULT 0,
    likes_count INT NOT NULL DEFAULT 0,
    is_marketplace_public BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_explore_category_created ON public.explore_prompts (category, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_explore_likes ON public.explore_prompts (likes_count DESC);

ALTER TABLE public.explore_prompts ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public prompts viewable by all" ON public.explore_prompts;
CREATE POLICY "Public prompts viewable by all" ON public.explore_prompts FOR SELECT USING (is_marketplace_public = TRUE);

-- 4. Jobs / Generations Table (Pay-to-Download + Remix Lineage)
CREATE TABLE IF NOT EXISTS public.jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    type TEXT NOT NULL DEFAULT 'IMAGE_GEN',
    status TEXT NOT NULL DEFAULT 'completed' CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    prompt_text TEXT NOT NULL,
    model_used TEXT NOT NULL DEFAULT 'flux',
    aspect_ratio VARCHAR(10) NOT NULL DEFAULT '1:1',
    seed BIGINT DEFAULT 42,
    credits_deducted NUMERIC(10, 2) NOT NULL DEFAULT 2.00,
    preview_image_url TEXT,
    master_image_url TEXT,
    remixed_from_prompt_id UUID REFERENCES public.explore_prompts(id) ON DELETE SET NULL,
    is_download_unlocked BOOLEAN NOT NULL DEFAULT FALSE,
    download_unlocked_at TIMESTAMPTZ,
    download_cost NUMERIC(10, 2) NOT NULL DEFAULT 2.00,
    deleted_at TIMESTAMPTZ DEFAULT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Ensure columns added in 002 exist even when 001_initial_schema.sql ran first
ALTER TABLE public.jobs ADD COLUMN IF NOT EXISTS prompt_text TEXT NOT NULL DEFAULT '';
ALTER TABLE public.jobs ADD COLUMN IF NOT EXISTS aspect_ratio VARCHAR(10) NOT NULL DEFAULT '1:1';
ALTER TABLE public.jobs ADD COLUMN IF NOT EXISTS seed BIGINT DEFAULT 42;
ALTER TABLE public.jobs ADD COLUMN IF NOT EXISTS remixed_from_prompt_id UUID REFERENCES public.explore_prompts(id) ON DELETE SET NULL;
ALTER TABLE public.jobs ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ DEFAULT NULL;

-- High Performance Partial Indexes (< 5ms at 10M rows)
CREATE INDEX IF NOT EXISTS idx_jobs_user_created ON public.jobs (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_active_user ON public.jobs (user_id, created_at DESC) WHERE deleted_at IS NULL;

ALTER TABLE public.jobs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users view own jobs" ON public.jobs;
CREATE POLICY "Users view own jobs" ON public.jobs FOR SELECT USING (auth.uid() = user_id);
DROP POLICY IF EXISTS "Users update own jobs" ON public.jobs;
CREATE POLICY "Users update own jobs" ON public.jobs FOR UPDATE USING (auth.uid() = user_id);

-- 5. Royalty Transactions Table (Financial Audit Trail)
CREATE TABLE IF NOT EXISTS public.royalty_transactions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    buyer_user_id UUID NOT NULL REFERENCES auth.users(id),
    creator_user_id UUID NOT NULL REFERENCES auth.users(id),
    prompt_id UUID NOT NULL REFERENCES public.explore_prompts(id),
    total_fee_charged NUMERIC(10, 2) NOT NULL,
    creator_royalty_credited NUMERIC(10, 2) NOT NULL,
    platform_fee_retained NUMERIC(10, 2) NOT NULL,
    funded_from TEXT NOT NULL DEFAULT 'purchased_balance',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.royalty_transactions ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users view relevant royalty logs" ON public.royalty_transactions;
CREATE POLICY "Users view relevant royalty logs" ON public.royalty_transactions FOR SELECT 
    USING (auth.uid() = buyer_user_id OR auth.uid() = creator_user_id);

-- 6. Database Trigger: Auto-Provision User Wallet with Configured Signup Credits (Default 500)
CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS trigger AS $$
DECLARE
    initial_credits NUMERIC(10, 2) := 500.00;
    setting_row RECORD;
BEGIN
    -- Read from app_settings if available
    SELECT (value#>>'{}')::NUMERIC INTO initial_credits 
    FROM public.app_settings 
    WHERE key = 'signup_credits';

    IF initial_credits IS NULL THEN
        initial_credits := 500.00;
    END IF;

    -- Provision Wallet
    INSERT INTO public.wallets (user_id, free_daily_balance, purchased_balance)
    VALUES (NEW.id, initial_credits, 0.00)
    ON CONFLICT (user_id) DO NOTHING;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;

CREATE OR REPLACE TRIGGER on_auth_user_created
    AFTER INSERT ON auth.users
    FOR EACH ROW EXECUTE FUNCTION public.handle_new_user();

-- 7. Storage Buckets (Public Read Access)
INSERT INTO storage.buckets (id, name, public)
VALUES 
    ('user_generations', 'user_generations', true),
    ('reference-images', 'reference-images', true)
ON CONFLICT (id) DO UPDATE SET public = true;

-- ============================================================================
-- SOURCE: 003_storage_upload_policy.sql
-- ============================================================================
-- ====================================================================
-- CRAFTAI STUDIO — STORAGE RLS POLICIES FOR USER REFERENCE UPLOADS
-- Allows public/anon uploads to the 'reference-images' bucket
-- ====================================================================

-- 0. Ensure required public storage buckets exist on fresh projects
INSERT INTO storage.buckets (id, name, public)
VALUES
  ('reference-images', 'reference-images', true),
  ('generations', 'generations', true)
ON CONFLICT (id) DO NOTHING;

-- 1. Note: RLS is already enabled by default on storage.objects (owned by supabase_storage_admin)

-- 2. Allow public/anon inserts into 'reference-images' bucket
DROP POLICY IF EXISTS "Allow public uploads to reference-images" ON storage.objects;
CREATE POLICY "Allow public uploads to reference-images"
ON storage.objects FOR INSERT
TO public
WITH CHECK (bucket_id = 'reference-images');

-- 3. Allow public/anon updates into 'reference-images' bucket
DROP POLICY IF EXISTS "Allow public updates to reference-images" ON storage.objects;
CREATE POLICY "Allow public updates to reference-images"
ON storage.objects FOR UPDATE
TO public
USING (bucket_id = 'reference-images');

-- 4. Allow public reads from 'reference-images' bucket
DROP POLICY IF EXISTS "Allow public reads from reference-images" ON storage.objects;
CREATE POLICY "Allow public reads from reference-images"
ON storage.objects FOR SELECT
TO public
USING (bucket_id = 'reference-images');

-- ============================================================================
-- SOURCE: 004_collections_and_search.sql
-- ============================================================================
-- ====================================================================
-- CRAFTAI STUDIO — MIGRATION 004 (PATCHED & PRODUCTION CERTIFIED)
-- COLLECTIONS, BOOKMARKS, EXPLORE METADATA & GIN UNIVERSAL SEARCH
-- ====================================================================

-- 1. Named Collections / Folders Table
CREATE TABLE IF NOT EXISTS public.collections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK (char_length(trim(name)) > 0),
    description TEXT,
    cover_image_url TEXT,
    item_count INT NOT NULL DEFAULT 0, -- O(1) counter-cache
    is_default BOOLEAN NOT NULL DEFAULT FALSE, -- Instagram 'All Saved' default folder
    is_private BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_collections_user ON public.collections (user_id, updated_at DESC);
ALTER TABLE public.collections ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users manage own collections" ON public.collections;
CREATE POLICY "Users manage own collections" ON public.collections
    FOR ALL USING ((SELECT auth.uid()) = user_id);

-- Auto-create 'All Saved' default collection for new users
CREATE OR REPLACE FUNCTION public.handle_new_user_default_collection()
RETURNS TRIGGER AS $$
BEGIN
    INSERT INTO public.collections (user_id, name, is_default, is_private)
    VALUES (NEW.id, 'All Saved', TRUE, TRUE)
    ON CONFLICT DO NOTHING;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;

-- 2. Collection Items (Polymorphic Bookmark Junction Table)
CREATE TABLE IF NOT EXISTS public.collection_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    collection_id UUID NOT NULL REFERENCES public.collections(id) ON DELETE CASCADE,
    job_id UUID REFERENCES public.jobs(id) ON DELETE CASCADE,
    explore_prompt_id UUID REFERENCES public.explore_prompts(id) ON DELETE CASCADE,
    image_url TEXT NOT NULL,
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_item_target CHECK (job_id IS NOT NULL OR explore_prompt_id IS NOT NULL)
);

-- Partial unique indexes to prevent duplicate bookmarks for jobs AND explore prompts
CREATE UNIQUE INDEX IF NOT EXISTS uq_collection_job 
    ON public.collection_items (collection_id, job_id) 
    WHERE job_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_collection_explore 
    ON public.collection_items (collection_id, explore_prompt_id) 
    WHERE explore_prompt_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_collection_items_col ON public.collection_items (collection_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_collection_items_user ON public.collection_items (user_id, created_at DESC);
ALTER TABLE public.collection_items ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users manage own collection items" ON public.collection_items;
CREATE POLICY "Users manage own collection items" ON public.collection_items
    FOR ALL USING ((SELECT auth.uid()) = user_id);

-- 3. Enhance public.jobs Table with Generation Metadata Columns
ALTER TABLE public.jobs 
    ADD COLUMN IF NOT EXISTS prompt_text TEXT,
    ADD COLUMN IF NOT EXISTS prompt TEXT,
    ADD COLUMN IF NOT EXISTS preview_image_url TEXT,
    ADD COLUMN IF NOT EXISTS master_image_url TEXT,
    ADD COLUMN IF NOT EXISTS tool_applied TEXT NOT NULL DEFAULT 'text_to_image',
    ADD COLUMN IF NOT EXISTS aspect_ratio VARCHAR(10) NOT NULL DEFAULT '1:1',
    ADD COLUMN IF NOT EXISTS dimensions VARCHAR(20) DEFAULT '1024x1024',
    ADD COLUMN IF NOT EXISTS seed BIGINT DEFAULT 42,
    ADD COLUMN IF NOT EXISTS generation_time_ms INT DEFAULT 0,
    ADD COLUMN IF NOT EXISTS metadata JSONB NOT NULL DEFAULT '{}'::jsonb;

-- Backfill aliases if legacy columns exist
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'jobs' AND column_name = 'prompt') THEN
        UPDATE public.jobs SET prompt_text = prompt WHERE prompt_text IS NULL AND prompt IS NOT NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'jobs' AND column_name = 'preview_url') THEN
        UPDATE public.jobs SET preview_image_url = preview_url WHERE preview_image_url IS NULL AND preview_url IS NOT NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'jobs' AND column_name = 'master_url') THEN
        UPDATE public.jobs SET master_image_url = master_url WHERE master_image_url IS NULL AND master_url IS NOT NULL;
    END IF;
END $$;

-- High-performance GIN index for full-text search across user creations
DROP INDEX IF EXISTS public.idx_jobs_prompt_fts;
CREATE INDEX idx_jobs_prompt_fts ON public.jobs 
USING gin (to_tsvector('english', COALESCE(prompt_text, '') || ' ' || COALESCE(prompt, '')));

-- 4. Enhance public.explore_prompts Table for Rich Details, Filtering & Universal Search
ALTER TABLE public.explore_prompts 
    ADD COLUMN IF NOT EXISTS masked_summary TEXT,
    ADD COLUMN IF NOT EXISTS preview_image_url TEXT,
    ADD COLUMN IF NOT EXISTS master_image_url TEXT,
    ADD COLUMN IF NOT EXISTS tool_applied TEXT NOT NULL DEFAULT 'text_to_image',
    ADD COLUMN IF NOT EXISTS aspect_ratio VARCHAR(10) NOT NULL DEFAULT '1:1',
    ADD COLUMN IF NOT EXISTS model_used VARCHAR(50) NOT NULL DEFAULT 'flux',
    ADD COLUMN IF NOT EXISTS dimensions VARCHAR(20) DEFAULT '1024x1024',
    ADD COLUMN IF NOT EXISTS seed BIGINT DEFAULT 42,
    ADD COLUMN IF NOT EXISTS metadata JSONB NOT NULL DEFAULT '{}'::jsonb;

-- Backfill aliases if legacy columns exist
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'explore_prompts' AND column_name = 'masked_prompt_summary') THEN
        UPDATE public.explore_prompts SET masked_summary = masked_prompt_summary WHERE masked_summary IS NULL AND masked_prompt_summary IS NOT NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'explore_prompts' AND column_name = 'preview_url') THEN
        UPDATE public.explore_prompts SET preview_image_url = preview_url WHERE preview_image_url IS NULL AND preview_url IS NOT NULL;
    END IF;
END $$;

-- Category created index for sub-5ms similar creation horizontal carousel queries
CREATE INDEX IF NOT EXISTS idx_explore_category_created ON public.explore_prompts (category, created_at DESC);

-- GIN index for text keyword search across explore feed (standardized with COALESCE)
DROP INDEX IF EXISTS public.idx_explore_prompts_fts;
CREATE INDEX idx_explore_prompts_fts ON public.explore_prompts 
USING gin (to_tsvector('english', 
    COALESCE(title, '') || ' ' || 
    COALESCE(masked_summary, '') || ' ' || 
    COALESCE(masked_prompt_summary, '') || ' ' || 
    COALESCE(category, '') || ' ' ||
    COALESCE(model_used, '')
));

-- ============================================================================
-- SOURCE: 005_database_performance_and_indexes.sql
-- ============================================================================
-- ====================================================================
-- CRAFTAI STUDIO — MIGRATION 005: PRODUCTION PERFORMANCE, INDEXES & RLS OPTIMIZATION
-- Industry Standard: O(1) Counter Cache, Subquery-Wrapped RLS, GIN Null-Safety
-- ====================================================================

-- 1. FIX GIN FULL-TEXT INDEX WITH COALESCE (Prevents NULL Index Collapse)
-- Standard Rule: String concatenation with NULL produces NULL in PostgreSQL.
-- Wrapping columns in COALESCE guarantees every row is indexed even if a field is empty.
DROP INDEX IF EXISTS public.idx_explore_prompts_fts;
CREATE INDEX idx_explore_prompts_fts ON public.explore_prompts 
USING gin (to_tsvector('english', 
    COALESCE(title, '') || ' ' || 
    COALESCE(masked_summary, '') || ' ' || 
    COALESCE(masked_prompt_summary, '') || ' ' || 
    COALESCE(category, '') || ' ' ||
    COALESCE(model_used, '')
));

-- 2. INDEX UNINDEXED FOREIGN KEYS (Eliminates Sequential Table Scans on Cascades & Joins)
CREATE INDEX IF NOT EXISTS idx_jobs_remixed_from 
    ON public.jobs (remixed_from_prompt_id) 
    WHERE remixed_from_prompt_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_royalty_prompt_id 
    ON public.royalty_transactions (prompt_id);

CREATE INDEX IF NOT EXISTS idx_royalty_creator_id 
    ON public.royalty_transactions (creator_user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_collection_items_explore 
    ON public.collection_items (explore_prompt_id) 
    WHERE explore_prompt_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_collection_items_job 
    ON public.collection_items (job_id) 
    WHERE job_id IS NOT NULL;

-- 3. COUNTER CACHE TRIGGER FOR COLLECTIONS (O(1) Instant Folder Size Without Joins)
ALTER TABLE public.collections 
    ADD COLUMN IF NOT EXISTS item_count INT NOT NULL DEFAULT 0;

CREATE OR REPLACE FUNCTION public.sync_collection_item_count()
RETURNS TRIGGER AS $$
BEGIN
    IF (TG_OP = 'INSERT') THEN
        UPDATE public.collections 
        SET item_count = item_count + 1, updated_at = NOW()
        WHERE id = NEW.collection_id;
        RETURN NEW;
    ELSIF (TG_OP = 'DELETE') THEN
        UPDATE public.collections 
        SET item_count = GREATEST(0, item_count - 1), updated_at = NOW()
        WHERE id = OLD.collection_id;
        RETURN OLD;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;

DROP TRIGGER IF EXISTS trg_collection_item_counter ON public.collection_items;
CREATE TRIGGER trg_collection_item_counter
    AFTER INSERT OR DELETE ON public.collection_items
    FOR EACH ROW EXECUTE FUNCTION public.sync_collection_item_count();

-- 4. OPTIMIZE RLS POLICIES FOR 10X FASTER EVALUATION (Wrap auth.uid() in SELECT)
-- Wrapping auth.uid() in (SELECT auth.uid()) tells PostgreSQL planner to execute it as an
-- initPlan ONCE per query instead of once PER ROW, drastically improving large scan speeds.
DROP POLICY IF EXISTS "Users view own jobs" ON public.jobs;
CREATE POLICY "Users view own jobs" ON public.jobs 
    FOR SELECT USING ((SELECT auth.uid()) = user_id);

DROP POLICY IF EXISTS "Users can view own wallet" ON public.wallets;
CREATE POLICY "Users can view own wallet" ON public.wallets 
    FOR SELECT USING ((SELECT auth.uid()) = user_id);

DROP POLICY IF EXISTS "Users manage own collections" ON public.collections;
CREATE POLICY "Users manage own collections" ON public.collections 
    FOR ALL USING ((SELECT auth.uid()) = user_id);

DROP POLICY IF EXISTS "Users manage own collection items" ON public.collection_items;
CREATE POLICY "Users manage own collection items" ON public.collection_items 
    FOR ALL USING ((SELECT auth.uid()) = user_id);

-- 5. AUTO-UPDATE UPDATED_AT TRIGGER
CREATE OR REPLACE FUNCTION public.handle_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_collections_updated_at ON public.collections;
CREATE TRIGGER trg_collections_updated_at
    BEFORE UPDATE ON public.collections
    FOR EACH ROW EXECUTE FUNCTION public.handle_updated_at();

DROP TRIGGER IF EXISTS trg_wallets_updated_at ON public.wallets;
CREATE TRIGGER trg_wallets_updated_at
    BEFORE UPDATE ON public.wallets
    FOR EACH ROW EXECUTE FUNCTION public.handle_updated_at();

-- ============================================================================
-- SOURCE: 006_schema_and_rls_fixes.sql
-- ============================================================================
-- ====================================================================
-- CRAFTAI STUDIO — MIGRATION 006: CRITICAL SCHEMA & RLS FIXES
-- Aligns Mobile App, Web Frontend & Backend Database Contracts
-- ====================================================================

-- 1. JOBS TABLE: Add job_id alias column and unique constraint
ALTER TABLE public.jobs 
    ADD COLUMN IF NOT EXISTS job_id TEXT;

-- Backfill job_id with id string if null
UPDATE public.jobs 
SET job_id = id::text 
WHERE job_id IS NULL;

-- Create unique index on job_id for clean upserts
CREATE UNIQUE INDEX IF NOT EXISTS uq_jobs_job_id ON public.jobs (job_id) WHERE job_id IS NOT NULL;

-- Also support prompt & preview_url column aliases for full backwards compatibility
ALTER TABLE public.jobs 
    ADD COLUMN IF NOT EXISTS prompt TEXT,
    ADD COLUMN IF NOT EXISTS preview_url TEXT;

UPDATE public.jobs SET prompt = prompt_text WHERE prompt IS NULL AND prompt_text IS NOT NULL;
UPDATE public.jobs SET preview_url = preview_image_url WHERE preview_url IS NULL AND preview_image_url IS NOT NULL;

-- 2. JOBS TABLE: Add INSERT policy for authenticated users
DROP POLICY IF EXISTS "Users insert own jobs" ON public.jobs;
CREATE POLICY "Users insert own jobs" ON public.jobs 
    FOR INSERT WITH CHECK ((SELECT auth.uid()) = user_id);

DROP POLICY IF EXISTS "Users view own jobs" ON public.jobs;
CREATE POLICY "Users view own jobs" ON public.jobs 
    FOR SELECT USING ((SELECT auth.uid()) = user_id);

DROP POLICY IF EXISTS "Users update own jobs" ON public.jobs;
CREATE POLICY "Users update own jobs" ON public.jobs 
    FOR UPDATE USING ((SELECT auth.uid()) = user_id);

-- 3. EXPLORE PROMPTS: Add INSERT & UPDATE policies for creators
DROP POLICY IF EXISTS "Users publish own prompts" ON public.explore_prompts;
CREATE POLICY "Users publish own prompts" ON public.explore_prompts 
    FOR INSERT WITH CHECK ((SELECT auth.uid()) = author_id);

DROP POLICY IF EXISTS "Users update own prompts" ON public.explore_prompts;
CREATE POLICY "Users update own prompts" ON public.explore_prompts 
    FOR UPDATE USING ((SELECT auth.uid()) = author_id);

DROP POLICY IF EXISTS "Public prompts viewable by all" ON public.explore_prompts;
CREATE POLICY "Public prompts viewable by all" ON public.explore_prompts 
    FOR SELECT USING (is_marketplace_public = TRUE OR (SELECT auth.uid()) = author_id);

-- 4. ATOMIC DATABASE RPC: deduct_user_credits
-- Safely deducts credits with row locking (Prevents double-spend race conditions)
CREATE OR REPLACE FUNCTION public.deduct_user_credits(
    p_user_id UUID,
    p_amount NUMERIC(10, 2),
    p_task_id TEXT DEFAULT NULL,
    p_reason TEXT DEFAULT 'generation'
)
RETURNS JSONB AS $$
DECLARE
    v_wallet RECORD;
    v_free_deduct NUMERIC(10, 2) := 0.00;
    v_purchased_deduct NUMERIC(10, 2) := 0.00;
    v_remaining_needed NUMERIC(10, 2) := p_amount;
    v_total_balance NUMERIC(10, 2);
    v_new_total NUMERIC(10, 2);
BEGIN
    -- 1. Fetch and row-lock the user wallet
    SELECT * INTO v_wallet 
    FROM public.wallets 
    WHERE user_id = p_user_id 
    FOR UPDATE;

    IF NOT FOUND THEN
        -- Auto-provision wallet if missing (500 free credits default)
        INSERT INTO public.wallets (user_id, free_daily_balance, purchased_balance)
        VALUES (p_user_id, 500.00, 0.00)
        RETURNING * INTO v_wallet;
    END IF;

    v_total_balance := COALESCE(v_wallet.free_daily_balance, 0.00) + COALESCE(v_wallet.purchased_balance, 0.00);

    -- 2. Check if sufficient balance
    IF v_total_balance < p_amount THEN
        RETURN jsonb_build_object(
            'success', FALSE,
            'error', 'Insufficient credit balance',
            'current_balance', v_total_balance,
            'required', p_amount
        );
    END IF;

    -- 3. Deduct first from free_daily_balance, then purchased_balance
    IF v_wallet.free_daily_balance >= v_remaining_needed THEN
        v_free_deduct := v_remaining_needed;
        v_remaining_needed := 0.00;
    ELSE
        v_free_deduct := v_wallet.free_daily_balance;
        v_remaining_needed := v_remaining_needed - v_wallet.free_daily_balance;
        v_purchased_deduct := v_remaining_needed;
    END IF;

    -- 4. Update wallet
    UPDATE public.wallets 
    SET 
        free_daily_balance = free_daily_balance - v_free_deduct,
        purchased_balance = purchased_balance - v_purchased_deduct,
        total_generations = total_generations + 1,
        updated_at = NOW()
    WHERE user_id = p_user_id;

    v_new_total := v_total_balance - p_amount;

    RETURN jsonb_build_object(
        'success', TRUE,
        'deducted', p_amount,
        'remaining_balance', v_new_total,
        'free_daily_balance', v_wallet.free_daily_balance - v_free_deduct,
        'purchased_balance', v_wallet.purchased_balance - v_purchased_deduct,
        'task_id', p_task_id
    );
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;

-- 5. ATOMIC DATABASE RPC: refund_user_credits
-- Safely restores credits if a generation fails on backend
CREATE OR REPLACE FUNCTION public.refund_user_credits(
    p_user_id UUID,
    p_amount NUMERIC(10, 2),
    p_task_id TEXT DEFAULT NULL,
    p_reason TEXT DEFAULT 'generation_failed'
)
RETURNS JSONB AS $$
DECLARE
    v_wallet RECORD;
    v_new_balance NUMERIC(10, 2);
BEGIN
    SELECT * INTO v_wallet 
    FROM public.wallets 
    WHERE user_id = p_user_id 
    FOR UPDATE;

    IF NOT FOUND THEN
        INSERT INTO public.wallets (user_id, free_daily_balance, purchased_balance)
        VALUES (p_user_id, p_amount, 0.00)
        RETURNING * INTO v_wallet;
    ELSE
        UPDATE public.wallets 
        SET 
            free_daily_balance = free_daily_balance + p_amount,
            updated_at = NOW()
        WHERE user_id = p_user_id;
    END IF;

    SELECT (COALESCE(free_daily_balance, 0.00) + COALESCE(purchased_balance, 0.00)) INTO v_new_balance
    FROM public.wallets 
    WHERE user_id = p_user_id;

    RETURN jsonb_build_object(
        'success', TRUE,
        'refunded', p_amount,
        'new_balance', v_new_balance,
        'task_id', p_task_id
    );
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;

-- ============================================================================
-- SOURCE: 007_artworks_table.sql
-- ============================================================================
-- Migration 007: Create public artworks table for marketplace publishing and community showcase
CREATE TABLE IF NOT EXISTS public.artworks (
    id TEXT PRIMARY KEY,
    user_id UUID REFERENCES auth.users(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    prompt TEXT NOT NULL,
    image_url TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'portrait',
    model TEXT NOT NULL DEFAULT 'FLUX.1 Schnell',
    remixes_count INT NOT NULL DEFAULT 0,
    likes_count INT NOT NULL DEFAULT 0,
    author_name TEXT NOT NULL DEFAULT 'Alex Rivera',
    author_handle TEXT NOT NULL DEFAULT '@alexrivera_ai',
    author_avatar TEXT NOT NULL DEFAULT 'AR',
    seed INT NOT NULL DEFAULT 42,
    width INT NOT NULL DEFAULT 512,
    height INT NOT NULL DEFAULT 512,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes for high-concurrency feeds and filtering
CREATE INDEX IF NOT EXISTS idx_artworks_category ON public.artworks(category);
CREATE INDEX IF NOT EXISTS idx_artworks_created_at ON public.artworks(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_artworks_user_id ON public.artworks(user_id);

-- Enable RLS
ALTER TABLE public.artworks ENABLE ROW LEVEL SECURITY;

-- 1. Anyone (public anon & authenticated) can view published artworks
DROP POLICY IF EXISTS "Anyone can view artworks" ON public.artworks;
CREATE POLICY "Anyone can view artworks" ON public.artworks
    FOR SELECT USING (true);

-- 2. Anyone can insert artworks
DROP POLICY IF EXISTS "Anyone can insert artworks" ON public.artworks;
CREATE POLICY "Anyone can insert artworks" ON public.artworks
    FOR INSERT WITH CHECK (true);

-- 3. Only the owner can update their own artworks
DROP POLICY IF EXISTS "Users can update own artworks" ON public.artworks;
CREATE POLICY "Users can update own artworks" ON public.artworks
    FOR UPDATE USING (
        auth.uid() = user_id 
        OR (user_id IS NULL AND auth.uid() IS NOT NULL)
    );

-- 4. Only the owner can delete their own artworks
DROP POLICY IF EXISTS "Users can delete own artworks" ON public.artworks;
CREATE POLICY "Users can delete own artworks" ON public.artworks
    FOR DELETE USING (auth.uid() = user_id);

-- Grant privileges
GRANT ALL ON public.artworks TO anon, authenticated, service_role;

-- ============================================================================
-- SOURCE: 008_remix_sessions_and_categories.sql
-- ============================================================================
-- ====================================================================
-- Migration 008: Remix Sessions, Master Categories, Credit Packages,
-- Two-Way Sync Triggers, and Creator Royalty Ledger
-- ====================================================================

-- 1. Master Categories Table & Foreign Keys
CREATE TABLE IF NOT EXISTS public.categories (
    id TEXT PRIMARY KEY DEFAULT gen_random_uuid()::text,
    slug VARCHAR(50) UNIQUE NOT NULL,
    name VARCHAR(100) NOT NULL,
    description TEXT,
    icon_name VARCHAR(50) NOT NULL DEFAULT 'auto_awesome',
    keywords TEXT[] NOT NULL DEFAULT '{}',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    sort_order INT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.categories ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public can view active categories" ON public.categories;
CREATE POLICY "Public can view active categories" ON public.categories
    FOR SELECT USING (is_active = true);
GRANT SELECT ON public.categories TO anon, authenticated;
GRANT ALL ON public.categories TO service_role;

-- Populate Standard Starter Categories
INSERT INTO public.categories (slug, name, icon_name, keywords, sort_order) VALUES
('photorealism', 'Photorealism', 'camera_alt', ARRAY['photo', 'photograph', '85mm', 'portrait', 'realistic', 'dslr', 'raw photo', 'kodak', 'hyperrealistic', 'film grain', 'cinematic photo'], 1),
('anime', 'Anime', 'palette', ARRAY['anime', 'manga', 'ghibli', 'makoto shinkai', 'cel shaded', 'waifu', 'kawaii', 'chibi', 'otaku', 'japanese animation'], 2),
('cyberpunk', 'Cyberpunk', 'electric_bolt', ARRAY['cyberpunk', 'neon', 'futuristic', 'cyborg', 'synthwave', 'sci-fi', 'hologram', 'mecha', 'blade runner', 'matrix'], 3),
('3d-render', '3D Render', 'view_in_ar', ARRAY['3d', 'render', 'octane', 'blender', 'unreal engine', 'cgi', 'isometric', 'pixar', 'claymation', 'digital 3d'], 4),
('character', 'Character', 'person', ARRAY['character', 'portrait', 'warrior', 'knight', 'woman', 'man', 'hero', 'villain', 'avatar', 'ethereal noblewoman', 'samurai'], 5),
('architecture', 'Architecture', 'apartment', ARRAY['architecture', 'building', 'house', 'interior', 'facade', 'modern villa', 'skyscraper', 'room design', 'urban'], 6),
('product', 'Product', 'inventory_2', ARRAY['product', 'mockup', 'bottle', 'packaging', 'watch', 'sneakers', 'commercial', 'cosmetics', 'gadget', 'merchandise'], 7),
('general', 'General', 'auto_awesome', ARRAY['art', 'illustration', 'creative', 'concept', 'abstract'], 99)
ON CONFLICT (slug) DO UPDATE SET 
    name = EXCLUDED.name,
    icon_name = EXCLUDED.icon_name,
    keywords = EXCLUDED.keywords,
    sort_order = EXCLUDED.sort_order;

-- Link category_id in jobs and explore_prompts
ALTER TABLE public.jobs 
    ADD COLUMN IF NOT EXISTS category VARCHAR(50) DEFAULT 'General',
    ADD COLUMN IF NOT EXISTS category_id TEXT REFERENCES public.categories(id) ON DELETE SET NULL;

ALTER TABLE public.explore_prompts 
    ADD COLUMN IF NOT EXISTS category_id TEXT REFERENCES public.categories(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_jobs_user_category ON public.jobs (user_id, category, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_explore_prompts_cat_lower ON public.explore_prompts (LOWER(category), created_at DESC);
CREATE INDEX IF NOT EXISTS idx_explore_prompts_category_id ON public.explore_prompts (category_id);

-- 2. Atomic Like Counter RPC
CREATE OR REPLACE FUNCTION public.toggle_prompt_like(prompt_id UUID, is_liked BOOLEAN)
RETURNS INT AS $$
DECLARE
    new_count INT;
BEGIN
    UPDATE public.explore_prompts
    SET likes_count = GREATEST(0, COALESCE(likes_count, 0) + (CASE WHEN is_liked THEN 1 ELSE -1 END))
    WHERE id = prompt_id
    RETURNING likes_count INTO new_count;

    UPDATE public.artworks
    SET likes_count = GREATEST(0, COALESCE(likes_count, 0) + (CASE WHEN is_liked THEN 1 ELSE -1 END))
    WHERE id = prompt_id::text;

    RETURN COALESCE(new_count, 0);
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;
GRANT EXECUTE ON FUNCTION public.toggle_prompt_like TO anon, authenticated, service_role;

-- 3. Dynamic Credit Packages Table & Payment Audit Ledger
CREATE TABLE IF NOT EXISTS public.credit_packages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    package_id TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    badge TEXT,
    price_inr NUMERIC(10, 2) NOT NULL,
    price_usd NUMERIC(10, 2) NOT NULL DEFAULT 1.99,
    credits INT NOT NULL,
    bonus_credits INT NOT NULL DEFAULT 0,
    features JSONB NOT NULL DEFAULT '[]'::jsonb,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    is_popular BOOLEAN NOT NULL DEFAULT FALSE,
    sort_order INT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.credit_packages ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public can view active packages" ON public.credit_packages;
CREATE POLICY "Public can view active packages" ON public.credit_packages
    FOR SELECT USING (is_active = TRUE);
GRANT SELECT ON public.credit_packages TO anon, authenticated;
GRANT ALL ON public.credit_packages TO service_role;

INSERT INTO public.credit_packages (package_id, name, badge, price_inr, price_usd, credits, bonus_credits, is_popular, sort_order, features)
VALUES 
('pack_starter_99', 'Starter Pack', 'Quick Trial', 99.00, 1.29, 100, 0, FALSE, 1, '["50 High-Res Generations", "FLUX & SDXL Access", "InstantID Character Lock", "Community Publishing"]'::jsonb),
('pack_creator_249', 'Creator Pack', 'Most Popular', 249.00, 2.99, 250, 50, TRUE, 2, '["150 High-Res Generations", "50 Free Bonus Credits", "4K Lossless Downloads", "Commercial Usage Rights", "Fast Queue Priority"]'::jsonb),
('pack_pro_499', 'Pro Studio Pack', 'Best Value', 499.00, 5.99, 500, 150, FALSE, 3, '["325 High-Res Generations", "150 Free Bonus Credits", "Unlimited 4K Upscaling", "All AI Editing Tools Included", "Instant Support"]'::jsonb),
('pack_master_999', 'Master Agency Pack', 'Max Power', 999.00, 11.99, 1000, 500, FALSE, 4, '["750 High-Res Generations", "500 Mega Bonus Credits", "Full Commercial License", "Zero Watermark", "VIP Generation Server"]'::jsonb)
ON CONFLICT (package_id) DO NOTHING;

CREATE TABLE IF NOT EXISTS public.payment_transactions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    package_id TEXT NOT NULL REFERENCES public.credit_packages(package_id),
    razorpay_order_id TEXT NOT NULL,
    razorpay_payment_id TEXT UNIQUE,
    razorpay_signature TEXT,
    amount_inr NUMERIC(10, 2) NOT NULL,
    credits_credited INT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    status TEXT NOT NULL DEFAULT 'created',
    payment_method TEXT,
    error_message TEXT,
    metadata JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_payment_transactions_user_id ON public.payment_transactions (user_id);
CREATE INDEX IF NOT EXISTS idx_payment_transactions_package_id ON public.payment_transactions (package_id);

ALTER TABLE public.payment_transactions ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users view own transactions" ON public.payment_transactions;
CREATE POLICY "Users view own transactions" ON public.payment_transactions
    FOR SELECT USING ((SELECT auth.uid()) = user_id);
GRANT ALL ON public.payment_transactions TO authenticated, service_role;

CREATE TABLE IF NOT EXISTS public.wallet_ledger (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    amount NUMERIC(10, 2) NOT NULL,
    balance_after NUMERIC(10, 2) NOT NULL,
    event_type TEXT NOT NULL,
    description TEXT NOT NULL,
    reference_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_wallet_ledger_user ON public.wallet_ledger(user_id, created_at DESC);
ALTER TABLE public.wallet_ledger ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users view own ledger" ON public.wallet_ledger;
CREATE POLICY "Users view own ledger" ON public.wallet_ledger
    FOR SELECT USING ((SELECT auth.uid()) = user_id);
GRANT ALL ON public.wallet_ledger TO authenticated, service_role;

-- 4. Persistent Remix Sessions Table
CREATE TABLE IF NOT EXISTS public.remix_sessions (
    id TEXT PRIMARY KEY,
    user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE,
    anchor_image_url TEXT NOT NULL,
    source_type VARCHAR(50) NOT NULL DEFAULT 'explore',
    remixed_from_prompt_id UUID REFERENCES public.explore_prompts(id) ON DELETE SET NULL,
    current_prompt TEXT NOT NULL,
    style_weight NUMERIC(3, 2) NOT NULL DEFAULT 0.60,
    turn_count INT NOT NULL DEFAULT 0,
    last_generated_job_id TEXT,
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    messages JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_remix_sessions_user ON public.remix_sessions(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_remix_sessions_prompt ON public.remix_sessions(remixed_from_prompt_id);

ALTER TABLE public.remix_sessions ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users manage own remix sessions" ON public.remix_sessions;
CREATE POLICY "Users manage own remix sessions" ON public.remix_sessions
    FOR ALL USING ((SELECT auth.uid()) = user_id OR user_id IS NULL);
GRANT ALL ON public.remix_sessions TO anon, authenticated, service_role;

-- 5. Creator Royalty RPCs
CREATE OR REPLACE FUNCTION public.increment_creator_royalty(
    p_creator_id UUID,
    p_amount NUMERIC(10, 2),
    p_prompt_id UUID DEFAULT NULL,
    p_buyer_id UUID DEFAULT NULL
)
RETURNS JSONB AS $$
DECLARE
    v_wallet public.wallets;
    v_new_balance NUMERIC(10, 2);
    v_prompt_title TEXT;
BEGIN
    IF p_prompt_id IS NOT NULL THEN
        SELECT title INTO v_prompt_title FROM public.explore_prompts WHERE id = p_prompt_id;
    END IF;
    v_prompt_title := COALESCE(v_prompt_title, 'Community Artwork');

    SELECT * INTO v_wallet FROM public.wallets WHERE user_id = p_creator_id FOR UPDATE;
    IF NOT FOUND THEN
        INSERT INTO public.wallets (user_id, free_daily_balance, purchased_balance, earned_royalty_balance, total_royalties_earned, credits)
        VALUES (p_creator_id, 500.00, 0.00, p_amount, p_amount, 500.00 + p_amount)
        RETURNING * INTO v_wallet;
    ELSE
        UPDATE public.wallets 
        SET 
            earned_royalty_balance = COALESCE(earned_royalty_balance, 0.00) + p_amount,
            total_royalties_earned = COALESCE(total_royalties_earned, 0.00) + p_amount,
            credits = credits + p_amount,
            updated_at = NOW()
        WHERE user_id = p_creator_id
        RETURNING * INTO v_wallet;
    END IF;

    v_new_balance := v_wallet.credits;

    INSERT INTO public.wallet_ledger (
        user_id, amount, balance_after, event_type, description, reference_id
    ) VALUES (
        p_creator_id,
        p_amount,
        v_new_balance,
        'royalty',
        'Creator Royalty: Community remix of "' || v_prompt_title || '" (+' || p_amount || ' Credits)',
        COALESCE(p_prompt_id::text, 'remix')
    );

    RETURN jsonb_build_object(
        'success', TRUE,
        'credited', p_amount,
        'new_balance', v_new_balance,
        'creator_id', p_creator_id
    );
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;
GRANT EXECUTE ON FUNCTION public.increment_creator_royalty TO authenticated, service_role;

CREATE OR REPLACE FUNCTION public.increment_prompt_remix_count(p_prompt_id UUID)
RETURNS INT AS $$
DECLARE
    new_count INT;
BEGIN
    UPDATE public.explore_prompts
    SET 
        remixes_count = COALESCE(remixes_count, 0) + 1,
        total_remixes = COALESCE(total_remixes, 0) + 1
    WHERE id = p_prompt_id
    RETURNING remixes_count INTO new_count;

    UPDATE public.artworks
    SET 
        remixes_count = COALESCE(remixes_count, 0) + 1,
        total_remixes = COALESCE(total_remixes, 0) + 1
    WHERE id = p_prompt_id::text;

    RETURN COALESCE(new_count, 1);
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;
GRANT EXECUTE ON FUNCTION public.increment_prompt_remix_count TO anon, authenticated, service_role;

-- ============================================================================
-- SOURCE: 009_trending_templates_and_prompts.sql
-- ============================================================================
-- ==============================================================================
-- Migration 009: Trending Images, Inspiration Prompts & Template Remix Engine
-- Unified schema & rich seed data for Web and Mobile discovery parity
-- ==============================================================================

-- 1. Ensure explore_prompts has all template and trending fields (both modern and legacy aliases)
ALTER TABLE public.explore_prompts 
    ADD COLUMN IF NOT EXISTS prompt TEXT,
    ADD COLUMN IF NOT EXISTS negative_prompt TEXT DEFAULT 'blurry, low quality, distorted, extra limbs, bad anatomy, text, watermark',
    ADD COLUMN IF NOT EXISTS masked_summary TEXT,
    ADD COLUMN IF NOT EXISTS masked_prompt_summary TEXT,
    ADD COLUMN IF NOT EXISTS preview_url TEXT,
    ADD COLUMN IF NOT EXISTS preview_image_url TEXT,
    ADD COLUMN IF NOT EXISTS image_url TEXT,
    ADD COLUMN IF NOT EXISTS master_image_url TEXT,
    ADD COLUMN IF NOT EXISTS master_url TEXT,
    ADD COLUMN IF NOT EXISTS prompt_cipher TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS cipher_iv TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS prompt_template TEXT,
    ADD COLUMN IF NOT EXISTS category TEXT DEFAULT 'Photorealism',
    ADD COLUMN IF NOT EXISTS model_used TEXT DEFAULT 'FLUX.1 Schnell',
    ADD COLUMN IF NOT EXISTS aspect_ratio VARCHAR(10) DEFAULT '1:1',
    ADD COLUMN IF NOT EXISTS dimensions VARCHAR(20) DEFAULT '1024x1024',
    ADD COLUMN IF NOT EXISTS seed BIGINT DEFAULT 42,
    ADD COLUMN IF NOT EXISTS tags TEXT[] DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS is_trending BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS is_featured BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS display_order INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS likes_count INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS total_remixes INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS remixes_count INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS author_name TEXT DEFAULT 'CraftAI Curated',
    ADD COLUMN IF NOT EXISTS author_handle TEXT DEFAULT '@craftai',
    ADD COLUMN IF NOT EXISTS author_avatar TEXT DEFAULT 'https://images.unsplash.com/photo-1534528741775-53994a69daeb?w=100&auto=format&fit=crop',
    ADD COLUMN IF NOT EXISTS base_remix_fee NUMERIC(10, 2) DEFAULT 4.00,
    ADD COLUMN IF NOT EXISTS author_royalty_cut NUMERIC(10, 2) DEFAULT 1.60,
    ADD COLUMN IF NOT EXISTS is_marketplace_public BOOLEAN NOT NULL DEFAULT TRUE;

-- 2. Drop NOT NULL constraints on legacy columns and user foreign keys so curated starter templates load smoothly
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'explore_prompts' AND column_name = 'masked_prompt_summary') THEN
        ALTER TABLE public.explore_prompts ALTER COLUMN masked_prompt_summary DROP NOT NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'explore_prompts' AND column_name = 'masked_summary') THEN
        ALTER TABLE public.explore_prompts ALTER COLUMN masked_summary DROP NOT NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'explore_prompts' AND column_name = 'master_url') THEN
        ALTER TABLE public.explore_prompts ALTER COLUMN master_url DROP NOT NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'explore_prompts' AND column_name = 'prompt_cipher') THEN
        ALTER TABLE public.explore_prompts ALTER COLUMN prompt_cipher DROP NOT NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'explore_prompts' AND column_name = 'cipher_iv') THEN
        ALTER TABLE public.explore_prompts ALTER COLUMN cipher_iv DROP NOT NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'explore_prompts' AND column_name = 'prompt_template') THEN
        ALTER TABLE public.explore_prompts ALTER COLUMN prompt_template DROP NOT NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'explore_prompts' AND column_name = 'author_id') THEN
        ALTER TABLE public.explore_prompts ALTER COLUMN author_id DROP NOT NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'explore_prompts' AND column_name = 'user_id') THEN
        ALTER TABLE public.explore_prompts ALTER COLUMN user_id DROP NOT NULL;
    END IF;
END $$;

-- 3. Synchronize image URLs and prompt aliases across platforms
UPDATE public.explore_prompts 
SET 
    image_url = COALESCE(image_url, preview_url, preview_image_url),
    preview_url = COALESCE(preview_url, preview_image_url, image_url),
    preview_image_url = COALESCE(preview_image_url, preview_url, image_url),
    remixes_count = COALESCE(remixes_count, total_remixes, 0),
    total_remixes = COALESCE(total_remixes, remixes_count, 0)
WHERE image_url IS NULL OR preview_url IS NULL;

-- 4. Create High-Speed Indexes
CREATE INDEX IF NOT EXISTS idx_explore_trending ON public.explore_prompts (is_trending, display_order ASC);
CREATE INDEX IF NOT EXISTS idx_explore_category_trending ON public.explore_prompts (category, is_trending, created_at DESC);

-- 5. Row Level Security Policy (Public Read)
ALTER TABLE public.explore_prompts ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Public can view marketplace prompts" ON public.explore_prompts;
CREATE POLICY "Public can view marketplace prompts" ON public.explore_prompts 
    FOR SELECT USING (is_marketplace_public = TRUE);

GRANT ALL ON public.explore_prompts TO anon, authenticated, service_role;

-- ==============================================================================
-- 6. Insert 12 100% Visually-Matched Curated Trending Templates
-- Populates both modern and legacy columns (masked_prompt_summary, masked_summary,
-- preview_url, preview_image_url, image_url, prompt, negative_prompt)
-- ==============================================================================

INSERT INTO public.explore_prompts (
    id, title, prompt, negative_prompt, masked_prompt_summary, masked_summary,
    category, model_used, aspect_ratio, dimensions,
    preview_url, preview_image_url, image_url, master_url, prompt_template,
    likes_count, total_remixes, remixes_count,
    author_name, author_handle, author_avatar, tags, is_trending, is_featured, display_order, is_marketplace_public
) VALUES
(
    '10000000-0000-4000-8000-000000000001',
    'Cyberpunk Neo-Tokyo Rain',
    'Cinematic wide night street in neo-Tokyo with towering illuminated neon signage, rain-slicked asphalt reflecting vibrant magenta and cyan lights, futuristic cyberpunk atmosphere, 8k resolution, photorealistic cinematic lighting',
    'blurry, low quality, distorted, extra limbs, bad anatomy, text, watermark',
    'Neo-Tokyo • Neon Street • Rain Reflections',
    'Neo-Tokyo • Neon Street • Rain Reflections',
    'Cyberpunk',
    'FLUX.1 Schnell',
    '9:16',
    '768x1344',
    'https://images.unsplash.com/photo-1503899036084-c55cdd92da26?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1503899036084-c55cdd92da26?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1503899036084-c55cdd92da26?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1503899036084-c55cdd92da26?w=800&auto=format&fit=crop',
    'Cinematic wide night street in neo-Tokyo with towering illuminated neon signage, rain-slicked asphalt reflecting vibrant magenta and cyan lights, futuristic cyberpunk atmosphere, 8k resolution, photorealistic cinematic lighting',
    1240, 485, 485,
    'Kaito Vance', '@kaitovance', 'https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?w=100&auto=format&fit=crop',
    ARRAY['cyberpunk', 'neon', 'rain', 'tokyo', 'street'],
    TRUE, TRUE, 1, TRUE
),
(
    '10000000-0000-4000-8000-000000000002',
    'Golden Hour Editorial Portrait',
    'High fashion editorial magazine cover portrait of a subject in warm golden hour sunset light, wind-blown hair, natural skin texture, visible freckles, dramatic rim light, soft creamy bokeh, 85mm f/1.2, photorealistic masterpiece',
    'plastic skin, airbrushed, cartoon, oversaturated, deformed, watermark',
    'Natural Beauty • Golden Hour • 85mm Bokeh',
    'Natural Beauty • Golden Hour • 85mm Bokeh',
    'Photorealism',
    'FLUX.1 Schnell',
    '1:1',
    '1024x1024',
    'https://images.unsplash.com/photo-1529626455594-4ff0802cfb7e?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1529626455594-4ff0802cfb7e?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1529626455594-4ff0802cfb7e?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1529626455594-4ff0802cfb7e?w=800&auto=format&fit=crop',
    'High fashion editorial magazine cover portrait of a subject in warm golden hour sunset light, wind-blown hair, natural skin texture, visible freckles, dramatic rim light, soft creamy bokeh, 85mm f/1.2, photorealistic masterpiece',
    1890, 720, 720,
    'Elena Rostova', '@elena_visuals', 'https://images.unsplash.com/photo-1494790108377-be9c29b29330?w=100&auto=format&fit=crop',
    ARRAY['portrait', 'goldenhour', 'fashion', 'editorial', 'photorealistic'],
    TRUE, TRUE, 2, TRUE
),
(
    '10000000-0000-4000-8000-000000000003',
    'Studio Luxury Perfume Splash',
    'Commercial luxury perfume bottle photography, clear faceted crystal glass flacon with delicate pink fragrance, surrounded by soft blush rose petals and floating water droplets, studio softbox lighting, shallow depth of field, high-end cosmetics advertisement',
    'blurry, low resolution, cheap, noisy, text, label distortion',
    'Luxury Perfume • Crystal Flacon • Rose Petals',
    'Luxury Perfume • Crystal Flacon • Rose Petals',
    'Commercial',
    'FLUX.1 Schnell',
    '1:1',
    '1024x1024',
    'https://images.unsplash.com/photo-1592945403244-b3fbafd7f539?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1592945403244-b3fbafd7f539?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1592945403244-b3fbafd7f539?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1592945403244-b3fbafd7f539?w=800&auto=format&fit=crop',
    'Commercial luxury perfume bottle photography, clear faceted crystal glass flacon with delicate pink fragrance, surrounded by soft blush rose petals and floating water droplets, studio softbox lighting, shallow depth of field, high-end cosmetics advertisement',
    950, 310, 310,
    'Studio Lux', '@studiolux_3d', 'https://images.unsplash.com/photo-1507003211169-0a1dd7228f2d?w=100&auto=format&fit=crop',
    ARRAY['product', 'commercial', 'perfume', 'luxury', 'cosmetics'],
    TRUE, TRUE, 3, TRUE
),
(
    '10000000-0000-4000-8000-000000000004',
    'Woodland Red Fox in Snow',
    'Close-up wildlife portrait of a fluffy red fox sitting in pristine white snow, warm golden winter sunlight rim-lighting the fur, soft bokeh pine forest background, national geographic style, crystal clear 8k resolution, shot on 400mm telephoto lens',
    '2D, flat, ugly, distorted, harsh shadows, cartoon, bad anatomy',
    'Red Fox • Sunlit Snow • National Geographic',
    'Red Fox • Sunlit Snow • National Geographic',
    'Wildlife',
    'FLUX.1 Schnell',
    '4:5',
    '896x1120',
    'https://images.unsplash.com/photo-1474511320723-9a56873867b5?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1474511320723-9a56873867b5?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1474511320723-9a56873867b5?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1474511320723-9a56873867b5?w=800&auto=format&fit=crop',
    'Close-up wildlife portrait of a fluffy red fox sitting in pristine white snow, warm golden winter sunlight rim-lighting the fur, soft bokeh pine forest background, national geographic style, crystal clear 8k resolution, shot on 400mm telephoto lens',
    2150, 890, 890,
    'Wild Horizon', '@wildhorizon', 'https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?w=100&auto=format&fit=crop',
    ARRAY['wildlife', 'fox', 'winter', 'snow', 'nature'],
    TRUE, TRUE, 4, TRUE
),
(
    '10000000-0000-4000-8000-000000000005',
    'Anime Sakura Blossom Stream',
    'Breathtaking night view of a serene Tokyo river canal arched over with blooming pink cherry blossom trees, glowing traditional paper lanterns casting soft pink and warm amber reflections on the water, Makoto Shinkai anime style, dreamy and atmospheric 4k',
    'bad anatomy, 3d, realistic photograph, western comic, low resolution',
    'Sakura River • Glowing Lanterns • Anime Dream',
    'Sakura River • Glowing Lanterns • Anime Dream',
    'Anime',
    'FLUX.1 Schnell',
    '16:9',
    '1344x768',
    'https://images.unsplash.com/photo-1524413840807-0c3cb6fa808d?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1524413840807-0c3cb6fa808d?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1524413840807-0c3cb6fa808d?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1524413840807-0c3cb6fa808d?w=800&auto=format&fit=crop',
    'Breathtaking night view of a serene Tokyo river canal arched over with blooming pink cherry blossom trees, glowing traditional paper lanterns casting soft pink and warm amber reflections on the water, Makoto Shinkai anime style, dreamy and atmospheric 4k',
    1680, 640, 640,
    'Sora Anime', '@sorashinkai', 'https://images.unsplash.com/photo-1494790108377-be9c29b29330?w=100&auto=format&fit=crop',
    ARRAY['anime', 'shinkai', 'sakura', 'lanterns', 'night'],
    TRUE, TRUE, 5, TRUE
),
(
    '10000000-0000-4000-8000-000000000006',
    'Futuristic Biophilic Pool Villa',
    'Architectural digest photo of an ultra-luxury modern biophilic villa with curved glass walls, cantilevered infinity pool overlooking lush tropical gardens, sunlit terrace with palm trees, clean modern lines, bright daylight, hyperrealistic architectural photography',
    'distorted walls, cartoon, messy structure, noisy, oversaturated',
    'Luxury Pool Villa • Palm Trees • Modern Architecture',
    'Luxury Pool Villa • Palm Trees • Modern Architecture',
    'Architecture',
    'FLUX.1 Schnell',
    '16:9',
    '1344x768',
    'https://images.unsplash.com/photo-1512917774080-9991f1c4c750?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1512917774080-9991f1c4c750?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1512917774080-9991f1c4c750?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1512917774080-9991f1c4c750?w=800&auto=format&fit=crop',
    'Architectural digest photo of an ultra-luxury modern biophilic villa with curved glass walls, cantilevered infinity pool overlooking lush tropical gardens, sunlit terrace with palm trees, clean modern lines, bright daylight, hyperrealistic architectural photography',
    1420, 390, 390,
    'ArchDaily AI', '@archdaily_ai', 'https://images.unsplash.com/photo-1500648767791-00dcc994a43e?w=100&auto=format&fit=crop',
    ARRAY['architecture', 'villa', 'pool', 'luxury', 'modern'],
    TRUE, TRUE, 6, TRUE
),
(
    '10000000-0000-4000-8000-000000000007',
    'Midnight Supercar Horizon',
    'Cinematic low-angle tracking shot of a sleek aerodynamic black sports car cruising on an open coastal highway during twilight, glowing red LED taillights, motion blur wheels, reflections of sunset sky on polished gloss metallic body, Top Gear automotive photography',
    'poor reflections, cartoon, toy car, low detail wheels, distorted perspective',
    'Black Supercar • Twilight Highway • LED Lights',
    'Black Supercar • Twilight Highway • LED Lights',
    'Concept Art',
    'FLUX.1 Schnell',
    '16:9',
    '1344x768',
    'https://images.unsplash.com/photo-1503376780353-7e6692767b70?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1503376780353-7e6692767b70?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1503376780353-7e6692767b70?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1503376780353-7e6692767b70?w=800&auto=format&fit=crop',
    'Cinematic low-angle tracking shot of a sleek aerodynamic black sports car cruising on an open coastal highway during twilight, glowing red LED taillights, motion blur wheels, reflections of sunset sky on polished gloss metallic body, Top Gear automotive photography',
    1340, 520, 520,
    'Velocity Lab', '@velocity_ai', 'https://images.unsplash.com/photo-1507003211169-0a1dd7228f2d?w=100&auto=format&fit=crop',
    ARRAY['car', 'supercar', 'highway', 'porsche', 'automotive'],
    TRUE, TRUE, 7, TRUE
),
(
    '10000000-0000-4000-8000-000000000008',
    'Majestic Forest Stag Spirit',
    'Magnificent wild stag with large branched antlers standing proudly in an ancient sunlit woodland, ethereal rays of light filtering through the tree canopy, lush green mossy forest floor, magical mythical nature photography, 8k crisp details',
    'ugly, deformed antlers, blurry, grainy, flat colors',
    'Forest Stag • Grand Antlers • Sunlit Woodland',
    'Forest Stag • Grand Antlers • Sunlit Woodland',
    'Wildlife',
    'FLUX.1 Schnell',
    '1:1',
    '1024x1024',
    'https://images.unsplash.com/photo-1484406566174-9da000fda645?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1484406566174-9da000fda645?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1484406566174-9da000fda645?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1484406566174-9da000fda645?w=800&auto=format&fit=crop',
    'Magnificent wild stag with large branched antlers standing proudly in an ancient sunlit woodland, ethereal rays of light filtering through the tree canopy, lush green mossy forest floor, magical mythical nature photography, 8k crisp details',
    1780, 610, 610,
    'Mythic Dreamer', '@mythic_dreamer', 'https://images.unsplash.com/photo-1494790108377-be9c29b29330?w=100&auto=format&fit=crop',
    ARRAY['wildlife', 'stag', 'deer', 'forest', 'nature'],
    TRUE, TRUE, 8, TRUE
),
(
    '10000000-0000-4000-8000-000000000009',
    'Retro Boho Sunglasses Portrait',
    'Vibrant vintage 70s summer fashion portrait of a stylish woman holding round sunglasses, retro bohemian crop top, warm sun-kissed skin, golden sunlight against a sunny backdrop, authentic Kodachrome film grain, analog color grade, effortless indie aesthetic',
    'digital render, modern plastic look, low detail, oversaturated neon, bad eyes',
    '70s Boho Chic • Round Sunglasses • Golden Summer',
    '70s Boho Chic • Round Sunglasses • Golden Summer',
    'Photorealism',
    'FLUX.1 Schnell',
    '9:16',
    '768x1344',
    'https://images.unsplash.com/photo-1469334031218-e382a71b716b?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1469334031218-e382a71b716b?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1469334031218-e382a71b716b?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1469334031218-e382a71b716b?w=800&auto=format&fit=crop',
    'Vibrant vintage 70s summer fashion portrait of a stylish woman holding round sunglasses, retro bohemian crop top, warm sun-kissed skin, golden sunlight against a sunny backdrop, authentic Kodachrome film grain, analog color grade, effortless indie aesthetic',
    1420, 530, 530,
    'Chloe Laurent', '@chloelaurent', 'https://images.unsplash.com/photo-1544005313-94ddf0286df2?w=100&auto=format&fit=crop',
    ARRAY['vintage', '70s', 'portrait', 'sunglasses', 'summer'],
    TRUE, TRUE, 9, TRUE
),
(
    '10000000-0000-4000-8000-000000000010',
    'Cosmic Mirror Ocean Sanctuary',
    'Surreal fantasy landscape of a lone sailboat on a perfectly calm mirror ocean under an awe-inspiring starry night sky and glowing purple galaxy nebula, surreal cosmic reflection on the water surface, serene and peaceful dreamscape, 8k wallpaper',
    'turbulent water, modern city, pollution, blurry stars, low resolution',
    'Cosmic Ocean • Starry Galaxy • Mirror Reflection',
    'Cosmic Ocean • Starry Galaxy • Mirror Reflection',
    'Surrealism',
    'FLUX.1 Schnell',
    '16:9',
    '1344x768',
    'https://images.unsplash.com/photo-1534447677768-be436bb09401?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1534447677768-be436bb09401?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1534447677768-be436bb09401?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1534447677768-be436bb09401?w=800&auto=format&fit=crop',
    'Surreal fantasy landscape of a lone sailboat on a perfectly calm mirror ocean under an awe-inspiring starry night sky and glowing purple galaxy nebula, surreal cosmic reflection on the water surface, serene and peaceful dreamscape, 8k wallpaper',
    1550, 480, 480,
    'Dreamscape AI', '@dreamscape_ai', 'https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?w=100&auto=format&fit=crop',
    ARRAY['surreal', 'fantasy', 'ocean', 'galaxy', 'stars'],
    TRUE, TRUE, 10, TRUE
),
(
    '10000000-0000-4000-8000-000000000011',
    'Neon Cyberpunk Studio Portrait',
    'Moody high-fashion cyberpunk studio portrait of a subject with slicked-back hair, striking dual neon lighting with electric cyan and magenta side highlights on cheekbones, dark cinematic gradient backdrop, flawless skin texture, 85mm prime lens f/1.4, vogue cyberpunk',
    'deformed eyes, blurry seams, flat texture, cartoonish, low resolution',
    'Cyan & Violet Neon • Studio Rim Light • Cyberpunk Chic',
    'Cyan & Violet Neon • Studio Rim Light • Cyberpunk Chic',
    'Cyberpunk',
    'FLUX.1 Schnell',
    '4:5',
    '896x1120',
    'https://images.unsplash.com/photo-1534528741775-53994a69daeb?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1534528741775-53994a69daeb?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1534528741775-53994a69daeb?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1534528741775-53994a69daeb?w=800&auto=format&fit=crop',
    'Moody high-fashion cyberpunk studio portrait of a subject with slicked-back hair, striking dual neon lighting with electric cyan and magenta side highlights on cheekbones, dark cinematic gradient backdrop, flawless skin texture, 85mm prime lens f/1.4, vogue cyberpunk',
    1920, 780, 780,
    'Kurogane Lab', '@kurogane_ai', 'https://images.unsplash.com/photo-1534528741775-53994a69daeb?w=100&auto=format&fit=crop',
    ARRAY['cyberpunk', 'portrait', 'neon', 'editorial', 'model'],
    TRUE, TRUE, 11, TRUE
),
(
    '10000000-0000-4000-8000-000000000012',
    'Nordic Minimalist Oak Living Room',
    'Interior design photography of a sunlit Scandinavian minimalist living room, natural light oak furniture, warm caramel leather sofa, large fiddle leaf fig plant in ceramic pot, neutral warm linen textiles, clean serene architecture, Kinfolk aesthetic, 8k resolution',
    'busy, cluttered, messy textures, cloudy, distorted lines, plastic furniture',
    'Nordic Oak • Caramel Leather • Sunlit Living Room',
    'Nordic Oak • Caramel Leather • Sunlit Living Room',
    'Architecture',
    'FLUX.1 Schnell',
    '1:1',
    '1024x1024',
    'https://images.unsplash.com/photo-1600210492486-724fe5c67fb0?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1600210492486-724fe5c67fb0?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1600210492486-724fe5c67fb0?w=800&auto=format&fit=crop',
    'https://images.unsplash.com/photo-1600210492486-724fe5c67fb0?w=800&auto=format&fit=crop',
    'Interior design photography of a sunlit Scandinavian minimalist living room, natural light oak furniture, warm caramel leather sofa, large fiddle leaf fig plant in ceramic pot, neutral warm linen textiles, clean serene architecture, Kinfolk aesthetic, 8k resolution',
    1100, 360, 360,
    'Nordic Spaces', '@nordicspaces', 'https://images.unsplash.com/photo-1507003211169-0a1dd7228f2d?w=100&auto=format&fit=crop',
    ARRAY['architecture', 'interior', 'minimalist', 'nordic', 'livingroom'],
    TRUE, TRUE, 12, TRUE
)
ON CONFLICT (id) DO UPDATE SET
    title = EXCLUDED.title,
    prompt = EXCLUDED.prompt,
    negative_prompt = EXCLUDED.negative_prompt,
    masked_prompt_summary = EXCLUDED.masked_prompt_summary,
    masked_summary = EXCLUDED.masked_summary,
    category = EXCLUDED.category,
    model_used = EXCLUDED.model_used,
    aspect_ratio = EXCLUDED.aspect_ratio,
    preview_url = EXCLUDED.preview_url,
    preview_image_url = EXCLUDED.preview_image_url,
    image_url = EXCLUDED.image_url,
    master_url = EXCLUDED.master_url,
    prompt_template = EXCLUDED.prompt_template,
    likes_count = EXCLUDED.likes_count,
    total_remixes = EXCLUDED.total_remixes,
    remixes_count = EXCLUDED.remixes_count,
    tags = EXCLUDED.tags,
    is_trending = EXCLUDED.is_trending,
    is_featured = EXCLUDED.is_featured,
    display_order = EXCLUDED.display_order;

-- ============================================================================
-- SOURCE: 010_ai_gateway_and_usage_logs.sql
-- ============================================================================
-- ==============================================================================
-- Migration 010: Multi-Provider AI Gateway, Dynamic Supabase Secrets,
--                Usage Telemetry & 2-Phase Atomic Credit Reservation
-- ==============================================================================
-- Design:
--   1. Keeps all live tables intact (wallets, wallet_ledger, jobs, explore_prompts, artworks).
--   2. Stores paid API keys in `ai_provider_secrets` (strictly service_role ONLY).
--   3. When a paid key is missing, backend automatically routes to `fallback_model_key` (local/free).
--   4. The moment an admin inserts a key in Supabase Dashboard, ConfigService hot-reloads
--      within 60s and unlocks the paid AI model with ZERO redeploy.
-- ==============================================================================

-- 1. AI Providers Catalog (Public metadata, NO secrets)
CREATE TABLE IF NOT EXISTS public.ai_providers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider_key TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    base_url TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    priority INT NOT NULL DEFAULT 100,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.ai_providers ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public can read active ai_providers" ON public.ai_providers;
CREATE POLICY "Public can read active ai_providers"
    ON public.ai_providers FOR SELECT USING (is_active = TRUE);
GRANT SELECT ON public.ai_providers TO anon, authenticated;
GRANT ALL ON public.ai_providers TO service_role;

-- 2. AI Provider Secrets (STRICTLY service_role ONLY — ZERO anon/authenticated access)
CREATE TABLE IF NOT EXISTS public.ai_provider_secrets (
    provider_key TEXT PRIMARY KEY REFERENCES public.ai_providers(provider_key) ON DELETE CASCADE,
    api_key TEXT NOT NULL DEFAULT '',
    extra_config JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.ai_provider_secrets ENABLE ROW LEVEL SECURITY;
-- Intentionally NO SELECT/INSERT/UPDATE/DELETE policies for anon or authenticated!
-- Only service_role (backend admin client) can read/manage secrets.
REVOKE ALL ON public.ai_provider_secrets FROM anon, authenticated;
GRANT ALL ON public.ai_provider_secrets TO service_role;

-- 3. Config-Driven AI Models Catalog
CREATE TABLE IF NOT EXISTS public.ai_models (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    model_key TEXT UNIQUE NOT NULL,
    provider_key TEXT NOT NULL REFERENCES public.ai_providers(provider_key) ON DELETE CASCADE,
    external_model_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    tasks TEXT[] NOT NULL DEFAULT ARRAY['text_to_image'],
    tier TEXT NOT NULL DEFAULT 'standard' CHECK (tier IN ('economy', 'standard', 'premium', 'editing')),
    credit_cost NUMERIC(10, 2) NOT NULL DEFAULT 2.00,
    fallback_model_key TEXT DEFAULT 'local_sdxl',
    capabilities JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    sort_order INT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.ai_models ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public can read active ai_models" ON public.ai_models;
CREATE POLICY "Public can read active ai_models"
    ON public.ai_models FOR SELECT USING (is_active = TRUE);
GRANT SELECT ON public.ai_models TO anon, authenticated;
GRANT ALL ON public.ai_models TO service_role;

-- 4. AI Usage & Cost Telemetry Logs
CREATE TABLE IF NOT EXISTS public.ai_usage_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID,  -- Nullable & no strict FK so dev/guest UUID (00000000-...) never fails with 23503
    job_id UUID,
    task_id TEXT,
    provider_key TEXT NOT NULL,
    model_key TEXT NOT NULL,
    operation TEXT NOT NULL DEFAULT 'text_to_image',
    input_tokens INT NOT NULL DEFAULT 0,
    output_tokens INT NOT NULL DEFAULT 0,
    image_count INT NOT NULL DEFAULT 1,
    resolution TEXT DEFAULT '1024x1024',
    provider_cost_usd NUMERIC(10, 6) NOT NULL DEFAULT 0.000000,
    credits_charged NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    latency_ms INT NOT NULL DEFAULT 0,
    is_fallback_used BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'completed',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ai_usage_logs_user_created ON public.ai_usage_logs (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_usage_logs_provider_model ON public.ai_usage_logs (provider_key, model_key, created_at DESC);

ALTER TABLE public.ai_usage_logs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Users can view own usage logs" ON public.ai_usage_logs;
CREATE POLICY "Users can view own usage logs"
    ON public.ai_usage_logs FOR SELECT USING (auth.uid() = user_id);
GRANT SELECT ON public.ai_usage_logs TO authenticated;
GRANT ALL ON public.ai_usage_logs TO service_role;

-- 5. Extend Existing `public.jobs` Table for Idempotency, Gateway Tracking & Reservations
ALTER TABLE public.jobs
    ADD COLUMN IF NOT EXISTS idempotency_key TEXT,
    ADD COLUMN IF NOT EXISTS provider_key TEXT,
    ADD COLUMN IF NOT EXISTS model_key TEXT,
    ADD COLUMN IF NOT EXISTS provider_job_id TEXT,
    ADD COLUMN IF NOT EXISTS estimated_cost NUMERIC(10, 2),
    ADD COLUMN IF NOT EXISTS actual_cost NUMERIC(10, 2),
    ADD COLUMN IF NOT EXISTS reserved_until TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS credit_status TEXT DEFAULT 'settled',
    ADD COLUMN IF NOT EXISTS parent_job_id UUID,
    ADD COLUMN IF NOT EXISTS version INT DEFAULT 1;

CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_user_idempotency
    ON public.jobs (user_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_jobs_stale_reserved
    ON public.jobs (status, reserved_until)
    WHERE credit_status = 'reserved';

-- 6. Seed Providers (Local/Free active immediately + Paid Providers ready for key injection)
INSERT INTO public.ai_providers (provider_key, display_name, base_url, is_active, priority)
VALUES
    ('local', 'Local Inference / Tools', 'http://127.0.0.1:8001', TRUE, 10),
    ('cloudflare', 'Cloudflare Workers AI', 'https://api.cloudflare.com/client/v4', TRUE, 20),
    ('huggingface', 'Hugging Face Inference', 'https://router.huggingface.co', TRUE, 30),
    ('fal', 'fal.ai Cloud Diffusion', 'https://queue.fal.run', TRUE, 40),
    ('openai', 'OpenAI Images & Vision', 'https://api.openai.com/v1', TRUE, 50),
    ('google', 'Google Gemini Multimodal', 'https://generativelanguage.googleapis.com', TRUE, 60),
    ('openrouter', 'OpenRouter Text Gateway', 'https://openrouter.ai/api/v1', TRUE, 70)
ON CONFLICT (provider_key) DO UPDATE SET
    display_name = EXCLUDED.display_name,
    base_url = EXCLUDED.base_url,
    updated_at = NOW();

-- 7. Seed Curated Models Catalog (Live verified slugs + Local fallback mapping)
INSERT INTO public.ai_models (
    model_key, provider_key, external_model_id, display_name,
    tasks, tier, credit_cost, fallback_model_key, capabilities, is_active, sort_order
)
VALUES
(
    'local_sdxl', 'local', 'sdxl-lightning-local', 'CraftAI Local Fast Engine',
    ARRAY['text_to_image', 'image_edit'], 'economy', 2.00, NULL,
    '{"supports_facelock": false, "supports_negative_prompt": true, "supports_transparency": false, "is_local": true}'::jsonb,
    TRUE, 1
),
(
    'cloudflare_flux', 'cloudflare', '@cf/black-forest-labs/flux-1-schnell', 'FLUX.1 Schnell (Serverless)',
    ARRAY['text_to_image'], 'economy', 2.00, 'local_sdxl',
    '{"supports_facelock": false, "supports_negative_prompt": false, "supports_transparency": false, "is_local": false}'::jsonb,
    TRUE, 2
),
(
    'flux_schnell', 'fal', 'fal-ai/flux/schnell', 'FLUX.1 Schnell (fal.ai)',
    ARRAY['text_to_image'], 'economy', 2.00, 'cloudflare_flux',
    '{"supports_facelock": false, "supports_negative_prompt": false, "supports_transparency": false, "aspect_ratio_map": {"1:1": "square_hd", "16:9": "landscape_16_9", "9:16": "portrait_16_9", "4:5": "portrait_4_3"}}'::jsonb,
    TRUE, 3
),
(
    'flux_pulid_facelock', 'fal', 'fal-ai/flux-pulid', 'FLUX PuLID (Face-Lock Remix)',
    ARRAY['face_lock_remix', 'text_to_image'], 'standard', 3.00, 'local_sdxl',
    '{"supports_facelock": true, "supports_negative_prompt": true, "supports_transparency": false}'::jsonb,
    TRUE, 4
),
(
    'gemini_flash_image', 'google', 'gemini-2.5-flash-image', 'Gemini 2.5 Flash Image (Edit)',
    ARRAY['text_to_image', 'image_edit'], 'editing', 3.00, 'local_sdxl',
    '{"supports_facelock": false, "supports_negative_prompt": false, "supports_transparency": false}'::jsonb,
    TRUE, 5
),
(
    'gpt_image_1', 'openai', 'gpt-image-1', 'GPT Image 1 (HD Studio)',
    ARRAY['text_to_image', 'image_edit'], 'premium', 4.00, 'cloudflare_flux',
    '{"supports_facelock": false, "supports_negative_prompt": false, "supports_transparency": true, "aspect_ratio_map": {"1:1": "1024x1024", "16:9": "1536x1024", "9:16": "1024x1536"}}'::jsonb,
    TRUE, 6
)
ON CONFLICT (model_key) DO UPDATE SET
    provider_key = EXCLUDED.provider_key,
    external_model_id = EXCLUDED.external_model_id,
    display_name = EXCLUDED.display_name,
    tasks = EXCLUDED.tasks,
    tier = EXCLUDED.tier,
    credit_cost = EXCLUDED.credit_cost,
    fallback_model_key = EXCLUDED.fallback_model_key,
    capabilities = EXCLUDED.capabilities,
    sort_order = EXCLUDED.sort_order,
    updated_at = NOW();

-- 8. Two-Phase Credit Reservation & Settlement RPCs (Row-Locked + Idempotent)
CREATE OR REPLACE FUNCTION public.reserve_user_credits(
    p_user_id UUID,
    p_amount NUMERIC,
    p_task_id TEXT DEFAULT NULL,
    p_idempotency_key TEXT DEFAULT NULL,
    p_ttl_seconds INT DEFAULT 300
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
    v_free NUMERIC;
    v_purch NUMERIC;
    v_total NUMERIC;
    v_deduct_free NUMERIC;
    v_deduct_purch NUMERIC;
    v_existing_job RECORD;
BEGIN
    -- Bypass credit checks for dev/guest sessions
    IF p_user_id IS NULL OR p_user_id = '00000000-0000-0000-0000-000000000000'::uuid THEN
        RETURN jsonb_build_object('success', TRUE, 'reserved', 0, 'is_dev', TRUE, 'remaining_balance', 500.0);
    END IF;

    IF p_amount <= 0 THEN
        RETURN jsonb_build_object('success', TRUE, 'reserved', 0, 'idempotent_hit', FALSE);
    END IF;

    -- Idempotency check: if already reserved for this key, do not double-charge
    IF p_idempotency_key IS NOT NULL THEN
        SELECT id, credit_status, estimated_cost INTO v_existing_job
        FROM public.jobs
        WHERE user_id = p_user_id AND idempotency_key = p_idempotency_key
        LIMIT 1;
        IF FOUND THEN
            RETURN jsonb_build_object(
                'success', TRUE,
                'idempotent_hit', TRUE,
                'reserved', COALESCE(v_existing_job.estimated_cost, p_amount),
                'job_id', v_existing_job.id
            );
        END IF;
    END IF;

    SELECT free_daily_balance, purchased_balance
    INTO v_free, v_purch
    FROM public.wallets
    WHERE user_id = p_user_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RETURN jsonb_build_object('success', FALSE, 'error', 'Wallet not found');
    END IF;

    v_total := COALESCE(v_free, 0) + COALESCE(v_purch, 0);
    IF v_total < p_amount THEN
        RETURN jsonb_build_object('success', FALSE, 'error', 'Insufficient credits', 'current_balance', v_total);
    END IF;

    v_deduct_free := LEAST(COALESCE(v_free, 0), p_amount);
    v_deduct_purch := p_amount - v_deduct_free;

    UPDATE public.wallets
    SET
        free_daily_balance = free_daily_balance - v_deduct_free,
        purchased_balance = purchased_balance - v_deduct_purch,
        updated_at = NOW()
    WHERE user_id = p_user_id;

    RETURN jsonb_build_object(
        'success', TRUE,
        'idempotent_hit', FALSE,
        'reserved', p_amount,
        'remaining_balance', v_total - p_amount,
        'reserved_until', (NOW() + make_interval(secs => p_ttl_seconds))
    );
END;
$$;

CREATE OR REPLACE FUNCTION public.settle_or_refund_credits(
    p_user_id UUID,
    p_task_id TEXT,
    p_reserved_amount NUMERIC,
    p_actual_cost NUMERIC,
    p_status TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
    v_refund NUMERIC := 0;
    v_updated_rows INT := 0;
BEGIN
    IF p_user_id IS NULL OR p_user_id = '00000000-0000-0000-0000-000000000000'::uuid THEN
        RETURN jsonb_build_object('success', TRUE, 'refunded', 0, 'is_dev', TRUE, 'status', p_status);
    END IF;

    -- Idempotent guard: only settle/refund if job is still in 'reserved' state (prevents double-refund race)
    UPDATE public.jobs
    SET
        credit_status = CASE WHEN p_status IN ('failed', 'cancelled', 'moderation_rejected') THEN 'refunded' ELSE 'settled' END,
        actual_cost = CASE WHEN p_status IN ('failed', 'cancelled', 'moderation_rejected') THEN 0 ELSE COALESCE(p_actual_cost, p_reserved_amount) END
    WHERE user_id = p_user_id
      AND job_id = p_task_id
      AND COALESCE(credit_status, 'reserved') = 'reserved';

    GET DIAGNOSTICS v_updated_rows = ROW_COUNT;
    IF v_updated_rows = 0 THEN
        RETURN jsonb_build_object('success', TRUE, 'refunded', 0, 'already_processed', TRUE);
    END IF;

    IF p_status IN ('failed', 'cancelled', 'moderation_rejected') THEN
        v_refund := GREATEST(0, COALESCE(p_reserved_amount, 0));
    ELSIF p_status = 'completed' AND p_actual_cost IS NOT NULL AND p_reserved_amount > p_actual_cost THEN
        v_refund := p_reserved_amount - p_actual_cost;
    END IF;

    IF v_refund > 0 THEN
        UPDATE public.wallets
        SET
            purchased_balance = purchased_balance + v_refund,
            updated_at = NOW()
        WHERE user_id = p_user_id;
    END IF;

    RETURN jsonb_build_object('success', TRUE, 'refunded', v_refund, 'status', p_status);
END;
$$;

-- 9. Stale Job Reaper (Auto-refunds jobs stuck in reserved state past TTL)
CREATE OR REPLACE FUNCTION public.reap_stale_reserved_jobs()
RETURNS INT
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
    v_job RECORD;
    v_count INT := 0;
BEGIN
    FOR v_job IN
        SELECT id, user_id, job_id, estimated_cost
        FROM public.jobs
        WHERE credit_status = 'reserved'
          AND status IN ('pending', 'processing')
          AND reserved_until IS NOT NULL
          AND reserved_until < NOW()
        FOR UPDATE SKIP LOCKED
    LOOP
        UPDATE public.wallets
        SET purchased_balance = purchased_balance + COALESCE(v_job.estimated_cost, 0),
            updated_at = NOW()
        WHERE user_id = v_job.user_id;

        UPDATE public.jobs
        SET status = 'failed',
            credit_status = 'refunded',
            actual_cost = 0
        WHERE id = v_job.id;

        v_count := v_count + 1;
    END LOOP;
    RETURN v_count;
END;
$$;

-- ============================================================================
-- SOURCE: 011_dynamic_templates_and_taxonomy.sql
-- ============================================================================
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

-- ============================================================================
-- SOURCE: 012_jobs_delete_rls_policy.sql
-- ============================================================================
-- Allow authenticated users to delete their own rows in public.jobs
-- (previously missing, causing direct Supabase client deletes to silently delete 0 rows).

DROP POLICY IF EXISTS "Users can delete own jobs" ON public.jobs;
CREATE POLICY "Users can delete own jobs"
  ON public.jobs
  FOR DELETE
  TO authenticated
  USING ((SELECT auth.uid()) = user_id);

-- ============================================================================
-- SOURCE: 013_security_rls_and_rpc_hardening.sql
-- ============================================================================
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

-- ============================================================================
-- SOURCE: SUPABASE_MODERATION_MIGRATION.sql
-- ============================================================================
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

CREATE OR REPLACE FUNCTION public.toggle_prompt_like(prompt_id UUID, is_liked BOOLEAN)
RETURNS INT AS $$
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
