-- =============================================================================
-- 019_user_generations_storage_policy.sql
-- Ensure the `user_generations` bucket is public-read and allows authenticated
-- clients (Web & Mobile) to upload/update their generated assets directly when
-- needed, while keeping ownership-scoped delete.
-- =============================================================================

INSERT INTO storage.buckets (id, name, public)
VALUES ('user_generations', 'user_generations', true)
ON CONFLICT (id) DO UPDATE SET public = true;

DROP POLICY IF EXISTS "Public read user_generations" ON storage.objects;
CREATE POLICY "Public read user_generations"
    ON storage.objects
    FOR SELECT
    USING (bucket_id = 'user_generations');

DROP POLICY IF EXISTS "Authenticated upload user_generations" ON storage.objects;
CREATE POLICY "Authenticated upload user_generations"
    ON storage.objects
    FOR INSERT
    TO authenticated
    WITH CHECK (bucket_id = 'user_generations');

DROP POLICY IF EXISTS "Authenticated update user_generations" ON storage.objects;
CREATE POLICY "Authenticated update user_generations"
    ON storage.objects
    FOR UPDATE
    TO authenticated
    USING (bucket_id = 'user_generations')
    WITH CHECK (bucket_id = 'user_generations');

DROP POLICY IF EXISTS "Authenticated delete own user_generations" ON storage.objects;
CREATE POLICY "Authenticated delete own user_generations"
    ON storage.objects
    FOR DELETE
    TO authenticated
    USING (bucket_id = 'user_generations' AND owner = auth.uid());
