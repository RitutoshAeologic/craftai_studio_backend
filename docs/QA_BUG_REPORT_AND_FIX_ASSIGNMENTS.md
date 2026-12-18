# CraftAI Studio — QA Audit & Bug Fix Assignment Report

**Date:** 2026-11-27  
**Scope:** Full-Stack Functional, Security, Load, Build, UI/UX, and Regression Testing across:
- **Backend:** `craftai_studio_backend` (`feature/multi-llm-configurable-gateway` @ `acb0661`)
- **Web:** `craftai_studio_web` (`craftai-web-stable` @ `a274893`)
- **Mobile:** `craftai_studio_mobile` (`features/LLM_integration` @ `98eb325`)

---

## Executive Test Summary

| Repository | Automated Checks Run | Result | Bugs Found |
|---|---|---|---|
| **Backend** | `TestClient` (50x load test, auth probe, input bounds, `/models` filters) | 50/50 load pass; **Security & Functional Gaps Found** | **5** (`1 P0`, `3 P1`, `1 P2`) |
| **Web** | `npx tsc --noEmit` + `npx next build --webpack` + static integration audit | Build & TS pass (`0` errors); **Integration & State Bugs Found** | **4** (`2 P1`, `2 P2`) |
| **Mobile** | `flutter analyze` + full `flutter test` (`267` tests) + UI/state audit | Analyze pass; **`255` passed, `12` FAILED** + Theme & Model bugs | **6** (`2 P0`, `3 P1`, `1 P2`) |

---

## 1. ⚙️ Backend Developer Assignments (`craftai_studio_backend`)

### [BE-BUG-01] `P0 Critical Security` — Production Auth Bypass in `get_current_user`
* **File:** `app/core/auth.py` (Lines 27–60)
* **Observed:** Even when `settings.ENVIRONMENT = "production"`, sending requests with **no `Authorization` header** or an **invalid Bearer token** still returns `dev_user` (`200 OK`) on `POST /api/v1/generation/dispatch` and `POST /api/v1/models/refresh`.
* **Impact:** Anyone on the internet can trigger unauthenticated AI generations and cache refreshes in production.
* **Required Fix:**
  * Check `settings.ENVIRONMENT.lower()`. In `production`, missing or invalid Bearer tokens **must** raise `HTTPException(status_code=401, detail="Authentication required")`.
  * Allow `dev_user` fallback **only** when `ENVIRONMENT` is `development` / `test` / `local`.
* **Verify:** Call `POST /api/v1/generation/dispatch` and `POST /api/v1/models/refresh` without token under `ENVIRONMENT="production"` ➔ must return `401`.

### [BE-BUG-02] `P1 High` — `"auto"` Model Missing from `GET /api/v1/models`
* **File:** `app/services/config_service.py` (`get_ai_models`)
* **Observed:** `GET /api/v1/models?task=face_lock_remix` returns `0` available models (`[]`) when `FAL_API_KEY` is absent, and Web's `setAvailableModels(liveList)` removes `"Auto (Recommended)"` from the Studio dropdown on live backend connection.
* **Required Fix:** Prepend a virtual `"auto"` entry (`model_key: "auto"`, `display_name: "Auto (Recommended)"`, `tasks: ["text_to_image", "image_edit", "face_lock_remix"]`, `is_available: True`, `active_mode: "auto_router"`) to `ConfigService.get_ai_models()`.
* **Verify:** `GET /api/v1/models?task=face_lock_remix` always includes `"auto"` with `is_available: true`.

### [BE-BUG-03] `P1 High` — Duplicate `idempotency_key` Re-Runs Diffusion Engine
* **File:** `app/services/generation_service.py` (`dispatch`)
* **Observed:** `reserve_user_credits` prevents double credit deduction in SQL, but `GenerationService.dispatch` still executes the full diffusion pipeline again on a duplicate `idempotency_key`.
* **Required Fix:** Before running any AI engine, query `public.jobs` for `(user_id, idempotency_key)`. If an existing completed/ready job is found, short-circuit and return its existing `GenerationDispatchResponse`.
* **Verify:** Two consecutive `POST /generation/dispatch` calls with identical `idempotency_key` run diffusion only **once** and return the same `task_id` & `direct_image_url`.

### [BE-BUG-04] `P1 High` — `enhance_prompt: true` & `MarketingPosterRequest` Fields Not Wired
* **Files:** `app/services/generation_service.py`, `app/schemas/tools.py` (Lines 241–255), `app/services/tool_service.py`
* **Observed:**
  1. Web and Mobile send `enhance_prompt: true/false`, but `GenerationService.dispatch` does not call `PromptService` when `enhance_prompt=True`.
  2. Mobile sends `layout_template` (normalized `0.0–1.0` boxes) and `export_format` (`png`/`pdf`) to `POST /api/v1/tools/marketing-poster`, which `MarketingPosterRequest` currently ignores.
* **Required Fix:**
  * When `req.enhance_prompt is True` and `not req.remixed_from_prompt_id`, invoke `PromptService.expand_prompt()` with a `2.5s` timeout & raw-prompt fallback.
  * Add `layout_template: Optional[Dict[str, Any]] = None` and `export_format: Optional[str] = "png"` to `MarketingPosterRequest` and honor them in `_render_marketing_poster`.

### [BE-BUG-05] `P2 Medium` — Whitespace-Only Prompt (`"   "`) Accepted with `200 OK`
* **File:** `app/schemas/generation.py` (`GenerationDispatchRequest`)
* **Observed:** Sending `{"prompt": "   ", "model": "auto"}` passes `min_length=1` and wastes ~28s running diffusion fallback.
* **Required Fix:** Strip `prompt` in `normalize_fields` and reject empty/whitespace strings (`422 Unprocessable Entity`).

---

## 2. 🌐 Web Developer Assignments (`craftai_studio_web`)

### [WEB-BUG-01] `P1 High` — Webcam / Base64 Selfie (`data:image/...`) Blocked by Backend SSRF Guard
* **Files:** `src/components/trending/TemplatePhotoRemixModal.tsx` (Line 110) & `src/app/studio/page.tsx` (Lines 763–766)
* **Observed:** Webcam capture creates a `data:image/jpeg;base64,...` URI and passes it directly inside `face_reference_urls`. The backend SSRF guard (`_is_safe_external_url`) only permits `http://` and `https://` URLs, causing Face-Lock to be skipped.
* **Required Fix:** Before calling `dispatchGeneration`, upload any `data:` URI in `faceUrls` via `/api/storage/upload` (Supabase Storage) and pass the resulting `https://` URL.

### [WEB-BUG-02] `P1 High` — Optimistic Credit Deduction Before `400`/`402` + Missing Top-Up Action
* **File:** `src/app/studio/page.tsx` (Lines 815–821 & 945–951)
* **Observed:**
  1. `localStorage` credits are deducted **before** `dispatchGeneration()` resolves. When backend returns `400 ModelUnavailableError` or `402 InsufficientCreditsError`, the UI shows a reduced balance until reload.
  2. On `InsufficientCreditsError` (`402`), only an error string is set—the Wallet Top-Up modal/route is not opened.
* **Required Fix:** Move the optimistic `localStorage` credit update to run **after** `dispatchGeneration()` succeeds (or roll back in `catch`), and trigger the Wallet Top-Up modal/CTA on `402`.

### [WEB-BUG-03] `P2 Medium` — Preserve `"Auto (Recommended)"` & Fix Offline `FALLBACK_AI_MODELS`
* **Files:** `src/app/studio/page.tsx` (Lines 200–202) & `src/lib/api/backend-client.ts` (Lines 118–150)
* **Observed:**
  1. `setAvailableModels(liveList)` overwrites `Auto (Recommended)` if backend `/models` doesn't include `"auto"`.
  2. `FALLBACK_AI_MODELS` marks `flux_schnell` and `flux_pulid_facelock` as `is_available: true` even though backend disables them when `FAL_API_KEY` is missing.
* **Required Fix:** Always ensure `"auto"` is prepended in `studio/page.tsx`, and set `is_available: false` on `flux_schnell` & `flux_pulid_facelock` in `FALLBACK_AI_MODELS` (only `auto` and `local_sdxl` should be `true` offline).

### [WEB-BUG-04] `P2 Medium` — Junk Binary `.docx` File Committed to Repo Root
* **File:** `CraftAI_Studio_Executive_Summary_and_Architecture_Overview.docx` (committed in `a274893`)
* **Required Fix:** Remove this binary `.docx` file from the repository.

---

## 3. 📱 Mobile Developer Assignments (`craftai_studio_mobile`)

### [MOB-BUG-01] `P0 Critical` — 12 Failing Tests in `flutter test` Regression Suite
* **Observed (`flutter test` output: `255` passed, `12` failed):**
  * **Studio (6 failures):**
    * `test/features/studio/studio_error_handling_test.dart`: *Credits are refunded and user stays on Studio tab when backend fails* (`Expected: <500.0>, Actual: <0.0>`)
    * `test/features/studio/studio_loading_and_concurrency_test.dart` (2 failures): *While loading is in progress: isBusy is true...* and *On error: loading states are cleanly reset to 0...*
    * `test/features/studio/studio_prompt_lifecycle_test.dart` (2 failures): *Tracks What User Typed, Gemini Refined...* and *Entering a new prompt after enhancement disarms stale master prompt...*
    * `test/features/studio/studio_and_library_updates_test.dart`: *CloudLibraryView renders Current and Collections tabs*
  * **Library & Explore (6 failures):**
    * `test/features/library/creation_detail_delete_flow_test.dart` (2 failures): delete confirmation dialog & purge
    * `test/features/explore/explore_image_detail_and_category_test.dart` (3 failures): full-page detail AppBar, photo tap navigation, category badge navigation
    * `test/features/explore/explore_flow_test.dart`: *SaveToCollectionSheet renders title and create folder action*
* **Required Fix:** Fix the regressions in `StudioController`, Library, and Explore views/tests until the full `flutter test` suite passes 100%.

### [MOB-BUG-02] `P0 Critical UX` — Profile Theme `'Active'` Badge Hardcoded on Luminous Aurora
* **File:** `lib/features/profile/views/profile_view.dart` (Line 435)
* **Observed:** Line 357 calculates `final isSelected = active == preset;`, **but Line 435 checks `if (preset == AppThemePreset.luminousAurora)`** instead of `if (isSelected)`.
* **Impact:** Changing the theme never moves the green `'Active'` tag—it stays stuck on Luminous Aurora.
* **Required Fix:** Change Line 435 from `if (preset == AppThemePreset.luminousAurora)` to `if (isSelected)`.

### [MOB-BUG-03] `P1 High` — Selected Theme Not Persisted Across App Restarts
* **File:** `lib/core/theme/theme_controller.dart` (Lines 11–25)
* **Observed:** `switchTheme(preset)` updates `currentPreset.value` in memory only—there is zero `SharedPreferences` / storage persistence.
* **Impact:** Restarting the app always resets the user's theme back to `Luminous Aurora`.
* **Required Fix:** Persist `preset.name` in `SharedPreferences` inside `switchTheme()` and restore it during app initialization / `ThemeController.onInit()`.

### [MOB-BUG-04] `P1 High` — Theme Switch Destroys `IndexedStack` State (Prompts & Scroll Reset)
* **File:** `lib/features/shell/views/home_shell_view.dart` (Line 254)
* **Observed:** `IndexedStack(key: ValueKey('stack_$activePreset'), ...)` forces Flutter to tear down and recreate all 5 tabs (`Explore`, `Studio`, `Tools`, `Library`, `Profile`) whenever the theme changes.
* **Required Fix:** Remove `ValueKey('stack_$activePreset')` from `IndexedStack` and make individual themed surfaces reactive via `Obx` / `Theme.of(context)` so switching themes preserves typed prompts, generation state, and scroll positions.

### [MOB-BUG-05] `P1 High` — Trending Selfie Remix Selects Unavailable Paid Models (`400` Risk)
* **File:** `lib/features/studio/presentation/controllers/studio_controller.dart` (Lines 1106–1118)
* **Observed:** `startTemplateRemixGeneration` sets `selectedModel.value = 'flux_pulid_facelock'` even if only `flux_schnell` was available, and sets `'gemini'`/`'chatgpt'` for those templates—which triggers `400 Model Unavailable` on the backend when paid keys are absent.
* **Required Fix:** Check `m.modelKey == 'flux_pulid_facelock' && m.isAvailable`; otherwise set `selectedModel.value = 'auto'`.

### [MOB-BUG-06] `P2 Medium` — Git Hygiene (Duplicate MD & Deleted Specs)
* **Observed:** Commit `98eb325` added duplicate `DEVELOPER_TASK_ASSIGNMENT_AI_GATEWAY 1.md`, and working tree has 6 deleted spec files (`BACKEND_AND_SUPABASE_MASTER_SPEC.md`, `CHATGPT_TRENDING_TEMPLATES_FLOW_SPEC.md`, `CODE_MAP.md`, `EXPLORE_COLLECTIONS_AND_SEARCH_DEV_SPEC.md`, `architecture.md`, `craftai_studio_platform_flow_and_architecture.md`).
* **Required Fix:** Delete `DEVELOPER_TASK_ASSIGNMENT_AI_GATEWAY 1.md` and restore the deleted spec files.

---

## 4. 🛠️ Senior DevOps / SRE Audit (Production Infra & Security Gaps)

Beyond app-level bugs, the following **6 DevOps / Infrastructure gaps** must be resolved before production scale-up:

### [OPS-01] `P0 Critical` — `reap_stale_reserved_jobs()` Is Never Scheduled
* **Observed:** `010_ai_gateway_and_usage_logs.sql` defines `public.reap_stale_reserved_jobs()`, but neither `pg_cron` nor a FastAPI background scheduler invokes it.
* **Impact:** If a container crashes or restarts mid-generation, reserved credits remain locked indefinitely.
* **Required Fix:** Schedule `SELECT public.reap_stale_reserved_jobs();` every 2–5 minutes via **Supabase `pg_cron`** (or an external cron/FastAPI lifespan task).

### [OPS-02] `P0 Critical Security` — Wide-Open CORS (`allow_origin_regex=".*"`) & Hardcoded `AES_SECRET_KEY`
* **Files:** `app/main.py` (Lines 18–25) & `app/core/config.py` (Line 51)
* **Observed:**
  1. `CORSMiddleware` allows `allow_origin_regex=r".*"` with `allow_credentials=True` (permits any third-party site to make credentialed requests).
  2. `AES_SECRET_KEY` defaults to `"0123456789abcdef..."` if omitted in `.env`.
* **Required Fix:** Restrict CORS origins via `ALLOWED_ORIGINS` env var in production, and fail startup if `ENVIRONMENT == "production"` and `AES_SECRET_KEY` is still the default placeholder.

### [OPS-03] `P1 High` — Multi-Worker (`WEB_WORKERS > 1`) Breaks In-Memory `ITaskStore` & WebSockets
* **File:** `Dockerfile` (Line 31: `WORKERS=${WEB_WORKERS:-1}`)
* **Observed:** Setting `WEB_WORKERS > 1` spawns separate Python processes with isolated memory. `POST /generation/dispatch` on Worker 1 cannot be seen by `GET /status/{task_id}` or `WS /ws/generation/{task_id}` on Worker 2.
* **Required Fix:** Keep `WEB_WORKERS=1` per container (scale horizontally with Supabase `jobs` polling/Realtime) until `ITaskStore` is backed by **Redis**.

### [OPS-04] `P1 High` — Missing API Rate Limiting on Heavy Endpoints
* **Observed:** No rate limiter (`slowapi` / reverse-proxy limit) on `/generation/dispatch` or `/tools/*`.
* **Impact:** One authenticated user or script can burst 100+ concurrent requests, causing OOM crashes or draining paid `fal.ai`/`OpenAI` quotas.
* **Required Fix:** Add per-user/per-IP rate limiting (e.g., `10 req/min` on `/generation/dispatch`, `20 req/min` on `/tools/*`) at Nginx/Cloudflare or via `slowapi`.

### [OPS-05] `P2 Medium` — `Dockerfile` Runs as `root` & Lacks `HEALTHCHECK`
* **File:** `Dockerfile` (Lines 1–31)
* **Observed:** Container runs as `root`, has no `HEALTHCHECK` directive, and uses ephemeral local disk (`storage/generations`) for fallback images (lost on redeploy).
* **Required Fix:** Add a non-root user (`USER appuser`), add `HEALTHCHECK --interval=30s --timeout=5s CMD curl -f http://localhost:${PORT:-8000}/api/v1/health || exit 1`, verify `.dockerignore` excludes `.env`/`.git`/`.venv`, and ensure Supabase Storage is always configured in production.

### [OPS-06] `P2 Medium` — Observability & Graceful Shutdown
* **Observed:** No Prometheus `/metrics`, Sentry/error-alerting hook, or `request_id` correlation header across FastAPI logs and provider calls.
* **Required Fix:** Add `X-Request-ID` middleware + structured JSON logs in production and configure Uvicorn `--timeout-graceful-shutdown 30` so in-flight generations finish cleanly during deployments.


