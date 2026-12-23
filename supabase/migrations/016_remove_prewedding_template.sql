-- ============================================================================
-- 016: Remove pre-wedding-couple template from app_templates
-- ============================================================================

DELETE FROM public.app_templates
WHERE slug = 'pre-wedding-couple'
   OR id = '33333333-0000-0000-0000-000000000001';
