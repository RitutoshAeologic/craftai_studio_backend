# CraftAI Studio — Session Handoff & Context Reference

Use this file in a new Antigravity account/chat to resume immediately with full context.

---

## 1. Infrastructure & Live Environments
- **Oracle Cloud VM (OCI):** `http://130.210.0.250` (Mumbai, Oracle Linux 9.8, `VM.Standard.A1.Flex` ARM64)
  - Docker stack (`ai_craft`, `ai_craft_devops/docker-compose.yml`): `nginx` (port `80`), `backend` (FastAPI, port `8000`, `WEB_WORKERS=1`, `MAX_CONCURRENT_ML_JOBS=4`), `frontend` (Next.js, port `3000`), `redis` (`redis:7-alpine`, port `6379`).
- **Supabase Project:** `https://naxvdlvlkysspvrpshln.supabase.co`
- **Mobile API Base URL:** `http://130.210.0.250/api/v1` (`lib/core/network/api_config.dart`)

---

## 2. Git Branches & Recent Commits (Local, Ready to Push)

### Mobile (`craftai_studio_mobile`)
- **Branch:** `feat/designer-ui-adoption` (cut from `features/LLM_integration`, currently `ahead 2` of `origin/feat/designer-ui-adoption`)
- **Latest Commits:**
  - `ecd7624` — `chore(release): update bundle id com.aeologic.craftaistudio, targetSdk 36, and iOS export compliance`
  - `2603f6f` — `fix(mobile): harden gallery/camera permissions, auth form reset, daysAgo, and font loading`
  - `909c35e` — `perf(explore): add trending score SQL migration, remote FeedSort, and server-side query filters`
  - `601d60d` — `feat(explore,auth): add per-user likes/downloads sync, fix auth overflows, and harden QA coverage`
  - `9632315` — `docs: add UI_ADOPTION_QA_AND_DIFF.md for QA and flow diff testing`
  - `b79a7c0` — `feat(ui): adopt designer UI, splash video, icons, and wire backend controllers`

### Backend (`craftai_studio_backend`)
- **Branch:** `feature/multi-llm-configurable-gateway` (currently `ahead 2` of `origin/feature/multi-llm-configurable-gateway`)
- **Latest Commits:**
  - `6d075ac` — `feat(moderation): add multilingual English/Hinglish/Hindi moderation, dynamic blocklist SQL, and safety filters`
  - `53669c9` — `perf(search): select explicit columns and apply model/tool filters in Supabase query`
  - *(Note: `Dockerfile` and `docs/` had pre-existing local edits left untouched.)*

---

## 3. What Was Implemented & Fixed

### A. Designer UI Adoption (Mobile)
- Adopted designer's Figma UI, `logo_animation.mp4` splash (`SplashGate`), app icons, `DesignScale` (440px), `NavPill` + `CreateFab` + `CreateMenu`, `ExploreScreen`, `SearchScreen`, `PostDetailsScreen`, `TemplateScreen`, `CreateScreen`, `ResultScreen` (`GenerationOrb`, `GlassOrb`, `RetroPrint`), `ToolScreen`, `LibraryScreen`, `ProfileScreen` (`ProfileRoute`), and dark-glass `LoginView` / `SignupView` / `ForgotPasswordView`.
- All core GetX controllers (`ShellController`, `StudioController`, `LibraryController`, `CollectionController`, `ExploreController`, `ToolsController`, `WalletController`, `ProfileController`, `AuthController`) registered in dependency order in `lib/main.dart`.
- Wired `designer_ai_facade.dart` to real `StudioController`, `ToolsController`, and `LibraryController` (and fixed `GoogleFonts.config.allowRuntimeFetching` removal so `Inter-Bold` never crashes).

### B. Permissions, Auth & Explore Fixes (Mobile)
- **Permissions (`lib/core/utils/permission_helper.dart`):** Added `ensureGallerySavePermission` (with "Open Settings" dialog when blocked) and routed `post_details_screen.dart`, `library_screen.dart`, `result_screen.dart`, `create_screen.dart`, `tool_screen.dart`, and `template_screen.dart` through `AppPermissionHelper`.
- **Auth Form Reset:** Added `AuthController.clearFormFields()` on Login ↔ Signup transitions and `signOut()`.
- **Explore & Trending:** Dynamic `daysAgo` from `createdAt`, remote `FeedSort` (`forYou`, `trending`, `liked`, `newest`), server-side `aspectRatios` & `searchQuery` filters in `explore_remote_datasource.dart`.

### C. Release Builds & Store Distribution
- **Bundle ID / Application ID:** `com.aeologic.craftaistudio` (Android + iOS `Runner` & `RunnerTests`).
- **Android Play Store Internal Testing:**
  - Signed with `android/app/craftaistudio.jks` (`keyAlias=craftAIStudio`, `android/key.properties` gitignored).
  - `minSdk = 24`, `targetSdk = 36`, `compileSdk = 36`, `ndkVersion = "28.2.13676358"`.
  - Release AAB (`65M`, ~`16.1 MB` Play Store install size) built via `cd android && ./gradlew bundleRelease`.
- **iOS TestFlight:**
  - Added `ITSAppUsesNonExemptEncryption = false` to `ios/Runner/Info.plist`.
  - Uploaded Build `1.0.0 (2)` (`✓ Testing` in Internal Testing; `Waiting for Review` in External Testing).
  - Always open `ios/Runner.xcworkspace` (not `.xcodeproj`) in Xcode so CocoaPods (`flutter_secure_storage`) links cleanly.

### D. Backend Moderation & Search Optimization
- **Multilingual Moderation (`app/services/moderation_service.py`):** Zero-cost English + Hinglish + Hindi (Devanagari) + leetspeak/obfuscation normalizer + dynamic Supabase `moderation_blocked_terms` table (60s TTL) + `inject_safety_negative_prompt()`.
- Wired into `app/api/v1/endpoints/prompt.py` (`/expand`, `/chat-delta`), `app/services/generation_service.py` (`dispatch`), `app/services/tool_service.py` (`execute_ai_background`, `generate_marketing_poster`), and `pollinations_client.py` (`safe=true`). Verified with `tests/test_moderation_service.py` (`16/16 passed`).
- **Search Query Optimization (`app/api/v1/endpoints/search.py`):** Explicit column select + server-side `model_used` and `tool_applied` filters.

---

## 4. SQL Migrations (In Repo)
1. `craftai_studio_mobile/SUPABASE_LIKES_DOWNLOADS_MIGRATION.sql` (run in Supabase)
2. `craftai_studio_mobile/SUPABASE_TRENDING_AND_QUERY_OPT.sql` (`trending_score` + `pg_trgm` GIN + composite indexes)
3. `craftai_studio_backend/SUPABASE_MODERATION_MIGRATION.sql` (`moderation_blocked_terms` table + starter seed)

---

## 5. Pending / Next Tasks (Not Yet Done or Deployed)
1. **Push local commits:** `git push` on both `craftai_studio_mobile` (`feat/designer-ui-adoption`) and `craftai_studio_backend` (`feature/multi-llm-configurable-gateway`).
2. **Deploy Backend Updates to Oracle VM (`130.210.0.250`):** Moderation + `search.py` updates are committed locally only — not yet deployed to Oracle VM.
3. **Run `SUPABASE_MODERATION_MIGRATION.sql`** in Supabase SQL Editor if not already run.
4. **Pollinations Quality Upgrade (Optional/Planned):** Register `PollinationsImageAdapter` in `provider_registry.py` + add `zimage`, `flux.2-klein-4b`, `flux.1-kontext-pro`, `mai-image-2.7-flash` to Supabase `ai_models`.
5. **Remaining Mobile UI Parity Items (see `craftai_studio_mobile/UI_ADOPTION_QA_AND_DIFF.md`):**
   - `LibraryScreen` Saved tab synced to `CollectionController.collections`
   - `Publish to Explore` & `4K Unlock` sheets in `LibraryScreen`
   - Expose extra AI tools (`Magic Grab`, `Object Eraser`, `Photo Colorizer`, `AI Expand`, `Product Detail`)
   - Move `trendingIdeas` from `designer_catalog.dart` to Supabase remote config.
