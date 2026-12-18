-- Allow authenticated users to delete their own rows in public.jobs
-- (previously missing, causing direct Supabase client deletes to silently delete 0 rows).

DROP POLICY IF EXISTS "Users can delete own jobs" ON public.jobs;
CREATE POLICY "Users can delete own jobs"
  ON public.jobs
  FOR DELETE
  TO authenticated
  USING ((SELECT auth.uid()) = user_id);
