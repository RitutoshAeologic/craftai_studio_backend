# CraftAI Studio — Multi-Provider AI Gateway: Architecture Review, Loopholes & Final Adoption Plan

**Document Purpose:** Technical review of the TL's Multi-Provider AI Image Generation & Template Composition proposal against our existing `craftai_studio_backend`, `craftai_studio_web`, `craftai_studio_mobile`, and Supabase PostgreSQL schema.  
**Decision Framework:** Categorizes every proposed component into:
1. **✅ ADOPT AS-IS** — Strong patterns we will implement directly.
2. **🛠️ FIX & ADOPT** — Good ideas that need loophole fixes, alternatives, or schema alignment before adoption.
3. **❌ DO NOT ADOPT** — Proposals that conflict with our live system, add unnecessary cost/bloat, or duplicate working infrastructure.

---

## Executive Decision Matrix

| Area | TL Proposal | Final Decision | Reason / Action |
|---|---|---|---|
| **AI Routing Strategy** | OpenRouter (Text) + Direct APIs (Image) | **✅ ADOPT** | Preserves native image controls (inpainting, masks, references, aspect ratios). |
| **Provider Abstraction** | `ImageProvider` ABC + `ProviderRegistry` | **✅ ADOPT** | Clean upgrade over hardcoded `HuggingFaceClient()` inside `diffusion_factory.py`. |
| **Model Config JSON** | DB/JSON-driven `image_models` catalog | **🛠️ FIX & ADOPT** | Adopt pattern; fix fake model IDs (`gpt-image-1.5`/`2.5`) & add `supports_facelock`, `supports_negative_prompt`, `aspect_ratio_map`. |
| **Face-Lock / Remix** | Missing from TL proposal | **🛠️ ADD (CRITICAL)** | CraftAI's core Selfie-to-Template flow requires dedicated `PuLID` / `InstantID` routing. |
| **OpenRouter Flow** | Forced on every generation request | **🛠️ FIX (ALTERNATIVE)** | Make conditional (`enhance_prompt: bool = False`); bypass for curated trending templates to save 2–4s latency & prevent prompt drift. |
| **Template Engine** | Playwright + Chromium inside FastAPI | **🛠️ FIX (ALTERNATIVE)** | Replace in-process Chromium with **Pillow + CairoSVG** (or Client Canvas + separate isolated worker) to prevent OOM & SSRF. |
| **Billing & Usage Logs** | `ai_usage_logs` + `idempotency_key` + Reserve/Refund | **🛠️ FIX & ADOPT** | Adopt `ai_usage_logs` & `idempotency_key`; add **Reservation TTL Reaper** + **Creator Royalty** support on existing `wallets`. |
| **Backend Folder Rewrite** | New `app/modules/...` & new endpoints | **❌ DO NOT ADOPT** | Keep existing `app/api/v1/router.py`, `app/services/`, `app/infrastructure/clients/` so Web & Mobile don't break. |
| **Duplicate DB Tables** | New `user_credits`, `generated_images` | **🛠️ KEEP `wallets`; SELECTIVELY ADOPT `generated_images`** | Keep `wallets` (genuinely superior: supports royalties + free daily balance). Keep `jobs`, and only add `generated_images` if we want multi-variation (4 images/job) & edit version trees. |
| **Local AI Tools** | Route all edits to Gemini 2.5 Flash Image | **❌ DO NOT ADOPT** | Keep existing zero-API-cost `app/infrastructure/tools/` (`bg_remover`, `upscaler`, `lama_inpaint`, `ddcolor`). |

---

## 1. ✅ What We Will ADOPT (High-Value Proposals)

1. **Hybrid Provider Architecture:**
   * **Text Intelligence:** OpenRouter (for prompt classification, delta refinement, and structured edit-intent parsing) with fallback to our existing Gemini/Groq clients.
   * **Image Generation & Editing:** Direct provider adapters (`fal.ai`, `OpenAI`, `Google Gemini`) so we never lose native parameters like multi-image references, masks, transparency, or quality tiers.
2. **`ImageProvider` Interface & `ProviderRegistry` Pattern:**
   * Every provider adapter implements a strict common contract (`generate`, `edit`, `get_job_status`) and raises explicit capability errors when an operation isn't supported (no silent wrong fallbacks).
3. **Config-Driven Model Catalog (`ai_providers` & `ai_models`):**
   * Moving model selection, pricing, and enabled/disabled toggles into PostgreSQL/Supabase (`ai_models` table + `ConfigService` 60s cache) instead of hardcoding model strings in code.
4. **`ai_usage_logs` Telemetry Table:**
   * Currently we track user credit deductions in `wallet_ledger`, but not actual provider API cost (`input_tokens`, `output_tokens`, `image_count`, `resolution`, `cost`, `currency`). Adding `ai_usage_logs` gives exact profit/margin visibility per model.
5. **Separation of Image Generation vs. Template Composition:**
   * AI models should only generate/edit the visual asset; text overlays, brand logos, and marketing layouts belong in a deterministic composition layer.
6. **Non-Destructive Image Versioning:**
   * Saving edited outputs as new asset rows linked to the original (`parent_generation_id` / `image_edit_history`) rather than overwriting original images.

---

## 2. 🛠️ What We Will FIX & ADOPT (Loopholes & Alternative Solutions)

### Fix 1: Verify Live Model IDs & Strip Unsupported Parameters
* **Loophole in TL Proposal:**
  * `GPT Image 1.5` and `GPT Image 2.5` are not standard live public API model IDs (OpenAI's live native image model is `gpt-image-1`).
  * TL's enhanced prompt outputs `negative_prompt`, but **FLUX.1 Schnell**, **GPT Image**, and **Gemini Flash Image** do not accept `negative_prompt` natively—passing it blindly causes `422` errors or silent failures.
* **Fix:**
  * Verify exact live endpoints before seeding `ai_models`:
    * Economy Draft: `fal-ai/flux/schnell` (fal.ai)
    * Standard Prompt-to-Image / Edit: `gpt-image-1` (OpenAI)
    * Natural-Language Image Edit: `gemini-2.5-flash-image` (Google)
    * Face-Lock Remix: `fal-ai/flux-pulid` or `InstantID` (fal.ai)
  * Add capability flags (`supports_negative_prompt`, `supports_facelock`, `supports_transparency`) and an **`aspect_ratio_map`** inside each `ai_models` record so the adapter strips unsupported params and translates `"16:9"` into provider-exact formats (`"1536x1024"` for OpenAI vs `"landscape_16_9"` for fal.ai).

---

### Fix 2: Add Face-Lock / Identity-Preserving Pipeline (Missing Core Feature)
* **Loophole in TL Proposal:**
  * CraftAI Studio's primary flow (Web & Mobile) is **Selfie / Photo Remix** into Trending Templates.
  * `FLUX.1 Schnell` does **not** preserve facial identity, and OpenAI/Gemini often alter faces or reject likeness edits.
* **Fix (What to Tell TL):**
  * Add `"face_lock_remix"` as a first-class task type in `ai_models` and the Model Router.
  * When `face_reference_urls` is non-empty in `GenerationDispatchRequest`, route to a dedicated Face-Lock adapter (`fal-ai/flux-pulid` / `InstantID` via our `DiffusionStrategyFactory` upgrade), NOT plain `FLUX.1 Schnell`.

---

### Fix 3: Alternative to Forcing OpenRouter on Every Request
* **Loophole in TL Proposal:**
  * Calling OpenRouter on *every* prompt adds **1.5s–4s latency**, increases token cost, creates a **single point of failure**, and **corrupts curated Trending Template prompts** (which are already fine-tuned).
* **Alternative Solution (Conditional Intelligence Layer):**
  1. **Add `enhance_prompt: bool = False` flag:**
     * **Skip OpenRouter** when the user selects a curated Trending Template (`remixed_from_prompt_id` is set) or turns off Auto-Enhance.
     * **Use OpenRouter** only when `enhance_prompt=True`, when the user's prompt is very short/vague (`< 8` words with `model="auto"`), or for **Edit Intent parsing** (`preserve` / `modify` / `new_background`).
  2. **Strict Timeout + Bypass Fallback:**
     * Put a `2.5s` timeout on OpenRouter. If OpenRouter times out or returns 5xx, fall back to our existing fast `Groq`/`Gemini` client or pass the user's raw prompt directly—**never fail an image generation just because prompt enhancement failed.**

---

### Fix 4: Alternative to Playwright Inside FastAPI Container
* **Loophole in TL Proposal:**
  * Running headless Chromium via Playwright inside the FastAPI backend container bloats Docker images by **+1 GB**, consumes **500 MB–1 GB RAM per render** (causing OOM crashes), lacks system fonts by default, and introduces **SSRF / XSS security risks** if user HTML/URLs are rendered without sandboxing.
  * Additionally, blind `fit: "cover"` center-cropping cuts off people's heads in portrait templates.
* **Alternative Solutions:**
  * **Primary Recommendation (Lightweight Server + Client Canvas):**
    1. **Client-Side Interactive Preview:** Render template previews, text edits, and drag/crop adjustments directly in **Flutter (`CustomPainter` / `RepaintBoundary`)** and **Web (`HTML5 Canvas` / SVG)** for instant 60fps UX without hitting the server on every keystroke.
    2. **Server-Side Final Export via `Pillow + CairoSVG`:** For final high-res PNG/JPG/PDF export on the backend, use **Pillow + CairoSVG** (instead of Chromium). It uses **~20–40 MB RAM**, renders in **< 100 ms**, has zero browser SSRF surface, and bundles `.ttf` fonts cleanly.
    3. **Face-Aware Smart Crop:** Use our existing saliency/vision bounding-box logic before placing portraits into templates so heads/subjects are never sliced off.
  * **Secondary Option (Only if Complex CSS Flexbox/Grid Templates are Mandatory):**
    * Isolate Playwright into a **separate stateless worker container** (never inside the FastAPI API server) with outbound network blocked (`--disable-dev-shm-usage`, strict URL allowlist to block `169.254.169.254` / `file://`, and HTML escaping).

---

### Fix 5: Billing, Background Jobs & Storage Hardening
* **Loopholes in TL Proposal:**
  1. **Stuck Credit Reservations:** If a worker crashes mid-job, reserved credits remain locked forever.
  2. **No Creator Royalty Settlement:** TL's billing ignores `base_remix_fee` and `author_royalty_cut` from our `explore_prompts` remix economy.
  3. **No Webhook Signature Verification:** Spoofed callbacks to `/jobs/webhook` could inject fake URLs or trigger unearned refunds.
  4. **Raw 4K PNGs in Feeds:** Loading unoptimized multi-MB PNGs breaks mobile Explore/History scroll performance.
  5. **PG Queue Double-Pick:** Polling a Postgres job table without `FOR UPDATE SKIP LOCKED` causes duplicate provider calls.
* **Fixes:**
  * Add **`idempotency_key` (`UNIQUE (user_id, idempotency_key)`)** and **`reserved_until`** on generation jobs + a **Reaper Cron** to auto-refund stale `QUEUED`/`PROCESSING` jobs after 5 minutes.
  * Keep credit mutations atomic via PostgreSQL `SELECT ... FOR UPDATE` RPCs and retain our **Creator Royalty** split on template remixes.
  * Enforce cryptographic webhook verification (e.g., fal.ai Ed25519/JWKS signature check).
  * Stream provider downloads directly to Supabase Storage and generate a lightweight **WebP `preview_url`** alongside **`master_url`**.
  * Add **Supabase Realtime / FCM Push Notification** fallback for mobile when the app is backgrounded during 20s+ jobs.

---

### Fix 6: Existing Schema & Codebase Alignment (Genuine Value Check)
Hum sirf wahi changes adopt karenge jo genuinely better hain (even if backend + frontend dono update karne padein):

1. **Why Keep `wallets` (Do NOT Replace with `user_credits`):**
   * Hamari existing `public.wallets` table mein `purchased_balance`, `earned_royalty_balance`, `free_daily_balance`, `total_generations`, aur `total_royalties_earned` (`CHECK >= 0`) already hain.
   * TL ki `user_credits` (`available_credits`, `used_credits`) isse **chhoti/incomplete** hai — usko adopt karne se hamara Creator Royalty aur Free Daily Credits logic toot jayega. Isliye `wallets` hi genuinely best schema hai.
2. **When `generated_images` IS Genuinely Better than Keeping Everything in `jobs`:**
   * Hamari `public.jobs` table mein abhi **1 job = 1 image** (`preview_url`, `master_url` directly `jobs` par hain).
   * Agar humein **1 prompt se 4 variations** generate karwane hain ya **Image Editing version history (`v1 -> v2 -> v3`)** clean rakhni hai, toh TL ka **`jobs` (job tracking) + `generated_images` (output assets with `parent_image_id` / `image_version`)** split genuinely zyada scalable hai!
   * **Clean Adoption Path:** `public.jobs` ko hi job table rakhein (add `idempotency_key`, `provider_id`, `model_id`, `actual_cost`, `reserved_until`), aur `generated_images` table add karein jab multi-variation / edit-tree launch karein (backend + frontend dono update karke).
3. **Other Genuinely Valuable Additions:**
   * Adopt `ai_providers`, `ai_models`, `ai_usage_logs` tables via Migration `010`.
   * Keep existing `/api/v1/prompt-engineering/*` + root aliases in `app/api/v1/router.py`, aur naye endpoints (`/models`, `/compositions`) isi router mein add karein.

---

## 3. ❌ What We Will NOT Adopt (And Why)

1. **Full Backend Folder Rewrite (`app/modules/...`):**
   * *Why:* `craftai_studio_backend` already has clean layering (`app/api/v1/endpoints/`, `app/services/`, `app/infrastructure/clients/`, `app/infrastructure/tools/`, `app/schemas/`). Moving everything to `app/modules/` adds zero user value and risks regressions across 10+ working routers. Instead, we implement `ImageProvider` + `ProviderRegistry` cleanly inside `app/infrastructure/clients/`.
2. **Replacing `wallets` with `user_credits` or `generations` with `generated_images`:**
   * *Why:* Our `wallets` table already handles `purchased_balance`, `earned_royalty_balance`, and atomic unlock/royalty ledgers, and both Web & Mobile query `generations` directly. Duplicating them would split user balances.
3. **Routing Basic Image Tools to Paid Gemini API:**
   * *Why:* We already have fast, zero-API-cost neural engines in `app/infrastructure/tools/` (`bg_remover_engine.py`, `lama_inpaint_service.py`, `upscaler_engine.py`, `ddcolor_service.py`). Background removal, upscaling, and colorization should stay on these dedicated tools instead of paying per-image Gemini API fees.

---

## 4. Unified Target JSON & Schema Specs (Ready to Adopt)

### A. Merged `image_models` Config JSON (For `ai_models` Table / `ConfigService`)
Combines TL's config-driven structure with our live validation & Face-Lock fixes:

```json
{
  "image_models": [
    {
      "id": "flux_schnell",
      "provider": "fal",
      "external_model_id": "fal-ai/flux/schnell",
      "tasks": ["text_to_image"],
      "tier": "economy",
      "credit_cost": 2.0,
      "supports_facelock": false,
      "supports_negative_prompt": false,
      "supports_transparency": false,
      "aspect_ratio_map": {
        "1:1": "square_hd",
        "16:9": "landscape_16_9",
        "9:16": "portrait_16_9",
        "4:5": "portrait_4_3"
      },
      "enabled": true
    },
    {
      "id": "flux_pulid_facelock",
      "provider": "fal",
      "external_model_id": "fal-ai/flux-pulid",
      "tasks": ["face_lock_remix"],
      "tier": "standard",
      "credit_cost": 3.0,
      "supports_facelock": true,
      "supports_negative_prompt": true,
      "supports_transparency": false,
      "enabled": true
    },
    {
      "id": "gpt_image_1",
      "provider": "openai",
      "external_model_id": "gpt-image-1",
      "tasks": ["text_to_image", "image_edit"],
      "tier": "premium",
      "credit_cost": 4.0,
      "supports_facelock": false,
      "supports_negative_prompt": false,
      "supports_transparency": true,
      "aspect_ratio_map": {
        "1:1": "1024x1024",
        "16:9": "1536x1024",
        "9:16": "1024x1536"
      },
      "enabled": true
    },
    {
      "id": "gemini_flash_image",
      "provider": "google",
      "external_model_id": "gemini-2.5-flash-image",
      "tasks": ["text_to_image", "image_edit"],
      "tier": "editing",
      "credit_cost": 3.0,
      "supports_facelock": false,
      "supports_negative_prompt": false,
      "supports_transparency": false,
      "enabled": true
    }
  ]
}
```

### B. Backward-Compatible Request Schema (`GenerationDispatchRequest` Extension)
Keeps all existing Web & Mobile fields intact while adding TL's routing & billing fields:

```json
{
  "task_id": "optional-client-uuid",
  "idempotency_key": "req_9f82a1c4",
  "prompt": "Cinematic neon street in neo-Tokyo...",
  "negative_prompt": "blurry, low quality",
  "model": "auto",
  "quality": "standard",
  "enhance_prompt": false,
  "aspect_ratio": "9:16",
  "face_reference_urls": ["https://.../user-selfie.jpg"],
  "anchor_image_url": "https://.../template-ref.jpg",
  "edit_instruction": null,
  "remixed_from_prompt_id": "10000000-0000-4000-8000-000000000001",
  "category": "Cyberpunk"
}
```

---

## 5. Summary Checklist to Share with TL

1. **Hybrid Gateway (`OpenRouter` + Direct Image APIs) & `ProviderRegistry`:** Agreed, we will implement this inside our existing `app/infrastructure/clients/` layer.
2. **Model IDs:** Need to replace `GPT Image 1.5` / `2.5` with verified live IDs (`gpt-image-1`, `fal-ai/flux/schnell`, `gemini-2.5-flash-image`) and strip `negative_prompt` on models that don't support it.
3. **Face-Lock Gap:** We must add a `face_lock_remix` route (`PuLID` / `InstantID`) because Selfie-to-Template remix is our core user flow.
4. **OpenRouter Alternative:** Don't force OpenRouter on every request—use `enhance_prompt: bool` so curated templates skip it (saving 2–4s latency and avoiding prompt drift) with a 2.5s timeout fallback.
5. **Playwright Alternative:** Avoid running headless Chromium inside FastAPI (high RAM + SSRF risk). Use Client Canvas preview + **Pillow + CairoSVG** for server export (or isolate Playwright into a separate sandboxed worker if complex HTML templates are strictly needed later).
6. **DB & Repo Alignment:** Keep live `wallets`, `generations`, `explore_prompts`, local `tools/`, and `/api/v1/*` routes intact; adopt `ai_providers`, `ai_models`, `ai_usage_logs`, and `idempotency_key` via an additive Migration `010`.
7. **User Model Choice vs. Feature-Based Routing:** Clarify whether users keep explicit model selection (`flux`, `gemini`, `chatgpt` + text LLM choice) or move to hidden feature/quality tiers (`Auto`), and how incompatible selections (e.g., FLUX for image editing) should behave.

---

## 6. Open Queries for TL: User-Based Model Choice vs. Feature-Based Routing

### Current Implementation vs. TL Proposal
* **What We Currently Have (Web, Mobile & Backend):**
  * Users have **explicit model choice** in the UI & API (`GenerationDispatchRequest.model`: `flux`, `gemini`, `chatgpt` with `tier_prices` in `ConfigService`; and `PromptExpandRequest.ai_model`: `gemini`, `groq`, `openai`, `claude`, `local`).
* **What TL Proposed:**
  * **Feature-based / Automatic Routing:** Low-cost draft $\rightarrow$ `FLUX.1 Schnell`, Prompt-to-image $\rightarrow$ `GPT Image`, Image Editing $\rightarrow$ `Gemini Flash Image`, HD $\rightarrow$ `GPT Image (fal.ai)`.

### Exact Questions to Confirm with TL
1. **UI Model Picker — Keep, Hide, or Hybrid (`Auto + Manual Override`)?**
   * Should we **keep** the user-facing model selector (e.g., *Auto (Recommended)* + manual choice of *FLUX / GPT Image / Gemini*), OR **remove** model names from UI and only expose quality/feature options (*Standard / HD / Edit*)?
2. **Incompatible Feature + Model Selection Handling:**
   * If user-based choice stays enabled and a user picks **FLUX.1 Schnell** (`text_to_image` only) for an **Image Editing** or **Face-Lock Remix** task, should the frontend **disable/filter out** incompatible models (driven by `GET /api/v1/models` capabilities), or should the backend **auto-override** to a compatible model (e.g., Gemini / PuLID) with a UI notice?
3. **Billing on Auto-Override:**
   * If a user selects a cheaper model (`2.0` credits) and the router switches to a premium/editing model (`3.0–4.0` credits) for capability or fallback reasons, does the user pay the **selected price** or the **actual executed model's price**?
4. **Text LLM User Choice (`ai_model`) via OpenRouter:**
   * Currently Prompt Copilot allows choosing `gemini / groq / openai / claude`. Under OpenRouter, should users still be able to pick their preferred Text LLM, or should Text LLM selection become 100% automatic/admin-configured?

---

## 7. Executive Final Review — Additional High-Impact Queries for TL

Before finalizing the implementation roadmap, here are **6 remaining executive-level decisions** to close all product, cost, and infrastructure gaps:

| # | Area | Conflict / Gap Found | Exact Question for TL |
|---|---|---|---|
| **1** | **Business Model (Royalty & Download Unlock)** | Our `jobs` & `wallets` support **Creator Royalties** (`author_royalty_cut`) and **Pay-to-Download** (`is_download_unlocked`, `download_cost`). TL's spec assumes pure **Pay-per-Generation**. | Are we keeping **Pay-to-Download + Creator Royalties** on top of the new gateway, or moving to pure **Pay-per-Generation (HD unlocked by default)**? |
| **2** | **Template Composition Priority (Canva vs. AI Remix)** | TL allocates major backend effort to a **Poster/Banner Template Composition Engine** (HTML/CSS/SVG/Pillow), whereas our live Web/Mobile focus is **AI Generation + Trending Selfie Remix + AI Tools**. | Is the **Banner/Poster Composition Engine** required for the immediate release, or should it be **deferred to a later phase** so we ship the AI Gateway + Face-Lock faster? |
| **3** | **OpenRouter vs. Existing Direct Text Clients** | `app/infrastructure/clients/` already has direct `gemini_llm_client.py`, `groq_client.py`, `openai_client.py`, `claude_client.py`. | Should **OpenRouter** be the **primary** text gateway (accepting extra hop/markup), or used as a **secondary fallback / multi-model router** alongside our existing fast Groq/Gemini clients? |
| **4** | **Queue & Realtime Infra (Redis/Celery vs. PG + Realtime)** | Our backend currently uses FastAPI background tasks + WebSocket progress (`WebSocketProgressMessage`), while TL mentions Celery+Redis or a PG queue. | For current scale, should we standardize on **PostgreSQL `FOR UPDATE SKIP LOCKED` + Supabase Realtime / FCM Push**, and defer **Redis + Celery** until concurrent load requires it? |
| **5** | **Selfie / Reference Photo Privacy & TTL** | Users upload personal selfies (`face_reference_urls`) sent to third-party APIs (`fal.ai` / `OpenAI` / `Gemini`). | Should uploaded user selfies be **auto-deleted after 24h** (privacy TTL) and served to providers via **short-lived signed URLs** instead of public storage paths? |
| **6** | **Safety Filter / Moderation Refund Policy** | Gemini & OpenAI frequently block benign human portraits/edits due to strict safety filters. | If a provider rejects a request due to moderation *after* credit reservation, should the system **auto-refund 100% of reserved credits** (and optionally auto-retry on a less restrictive provider)? |

---

## 8. Peer Developer Review — What to Merge & What to Fix

A second technical review (`Next.js Full-Stack Architecture & Gap Analysis`) correctly identified our live stacks (`Next.js 15 / React 19`, `Flutter`, `tool_service._render_marketing_poster`, `generation_service._optimize_prompt_for_diffusion`, and `FOR UPDATE` wallet RPCs) and proposed a strong **Dual-Stage Canvas Rendering** pattern. Below is how we merge it while fixing its remaining gaps:

| Peer Review Item | Status | Action / Fix |
|---|---|---|
| **Dual-Stage Client Canvas (`Konva.js`) + Backend `Pillow` Export** | **✅ MERGE (WITH FIX)** | Adopt client-side 60fps preview + server-side 300 DPI export, **but enforce normalized `0.0–1.0` coordinates and shared `.ttf` fonts** so Web/Mobile preview and Pillow PNG export match pixel-for-pixel. |
| **Model Slugs (`dall-e-3`, `imagen-3.0-generate-002`)** | **🛠️ FIX** | Do **not** downgrade to `dall-e-3` (no edit/transparency) or `imagen-3.0` (no editing). Use verified **`gpt-image-1`**, **`gemini-2.5-flash-image`**, **`fal-ai/flux/schnell`**, and **`fal-ai/flux-pulid`**. |
| **Face Conditioning via Text Descriptors** | **🛠️ FIX** | Gemini Vision text descriptors alone do not lock human likeness. Add dedicated **`fal-ai/flux-pulid` / `InstantID`** adapter for true Selfie-to-Template Face-Lock. |
| **Roadmap Order (Billing in Phase 4)** | **🛠️ FIX (MOVE TO PHASE 1)** | Move **2-phase credit reservation, `idempotency_key`, and TTL reaper** to **Phase 1** alongside `fal.ai` / `OpenAI` launch—never launch paid APIs without double-spend protection. |
| **Pollinations Fallback** | **⚠️ DEPRIORITIZE** | Current Pollinations key returns `HTTP 402 Payment Required`; do not rely on it as a guaranteed free fallback. |

---

## 9. Concrete Implementation Plan: Backend, Web & Mobile Changes

### A. Backend (`craftai_studio_backend` — FastAPI + Supabase)
1. **Database (Incremental Migration `010`):**
   * Create `ai_providers`, `ai_models` (with `external_model_id`, `tasks`, `supports_facelock`, `supports_negative_prompt`, `aspect_ratio_map`, `credit_cost`), and `ai_usage_logs`.
   * Extend `public.jobs` with `idempotency_key` (`UNIQUE (user_id, idempotency_key)`), `provider_id`, `model_id`, `actual_cost`, `reserved_until`, `provider_job_id`.
   * Optionally add `generated_images` (with `parent_image_id`, `image_version`, `preview_url`, `master_url`) when enabling multi-variation & edit history trees.
   * **Keep** `public.wallets`, `wallet_ledger`, `explore_prompts`, `artworks`, and `remix_sessions`.
2. **AI Gateway & Clients (`app/infrastructure/clients/`):**
   * Introduce `ImageProvider` ABC (`generate`, `edit`, `get_job_status`) + `ProviderRegistry` inside `app/infrastructure/clients/`.
   * Add `fal_client.py` (`fal-ai/flux/schnell` + `fal-ai/flux-pulid` for Face-Lock), `openai_image_client.py` (`gpt-image-1`), `gemini_image_client.py` (`gemini-2.5-flash-image`), and `openrouter_client.py` (with `2.5s` timeout + fallback to existing Groq/Gemini clients).
   * Preserve `_optimize_prompt_for_diffusion` in `generation_service.py` and keep `app/infrastructure/tools/` (`bg_remover_engine.py`, `lama_inpaint_service.py`, `upscaler_engine.py`, `ddcolor_service.py`) for local zero-cost edits.
3. **Schemas & Routes (`app/schemas/` & `app/api/v1/`):**
   * Update `GenerationDispatchRequest` (`app/schemas/generation.py`) with optional `quality` (`economy|standard|premium`), `enhance_prompt: bool = False`, and `idempotency_key`.
   * Add `GET /api/v1/models` (exposing enabled models, capabilities, and credit prices to Web/Mobile) and keep all existing `/api/v1/prompt-engineering/*` + root routes intact.
4. **Billing, Security & Composition:**
   * Implement 2-phase credit hold -> settle/refund RPC + 5-min stale-job Reaper + webhook Ed25519/HMAC verification.
   * Generate lightweight **WebP `preview_url`** alongside `master_url`.
   * Upgrade `tool_service._render_marketing_poster` into a dynamic **Pillow + CairoSVG** composite engine reading normalized `0.0–1.0` JSONB layout templates + face-aware smart crop.

---

### B. Web Frontend (`craftai_studio_web` — Next.js 15 / React 19)
1. **Dynamic Model Selector & Capability Filtering:**
   * Fetch `GET /api/v1/models` instead of hardcoding `flux / gemini / chatgpt` labels; disable or hide models that don't support the active task (`text_to_image` vs `image_edit` vs `face_lock_remix`).
   * Display live per-model credit cost (`credit_cost`) and support `Auto (Recommended)` if approved by TL.
2. **Dispatch Payload & Idempotency (`src/lib/api/backend-client.ts`):**
   * Generate a client-side `idempotency_key` (UUID per submit click) to prevent double-billing on retries/double-clicks.
   * Send `enhance_prompt: false` automatically when remixing a curated Trending Template (`remixed_from_prompt_id` present); allow user toggle for freeform prompts.
3. **Dual-Stage Template Editor (Phase 3 / When Enabled):**
   * Build interactive `'use client'` template editor using **HTML5 Canvas / `Konva.js`** with `next/font` + shared `.ttf` font files and normalized `0.0–1.0` coordinates.
   * Send final coordinates + text overrides to FastAPI for **300 DPI Pillow/CairoSVG** master export.
4. **Image Domains & Realtime:**
   * Whitelist `fal.media`, `v3.fal.media`, and OpenAI/Supabase CDN domains in `next.config.ts`.
   * Keep WebSocket progress hook (`ws/generation/{task_id}`) with Supabase `jobs` polling fallback.

---

### C. Mobile Frontend (`craftai_studio_mobile` — Flutter / GetX / Dio)
1. **Model Selector & Capability UI (`studio_model_sheet.dart` & `studio_controller.dart`):**
   * Hydrate model chips dynamically from `GET /api/v1/models` (cached locally with `ConfigService` fallback) showing capability tags (*Fast*, *HD*, *Face-Lock*, *Edit*) and credit cost.
   * Send `idempotency_key` and `enhance_prompt: false` on Trending Template Selfie Remix (`startTemplateRemixGeneration`).
2. **Prompt & Edit Models (`prompt_expand_model.dart`):**
   * Support optional structured metadata (`subject`, `environment`, `lighting`, `camera`, `negative_prompt`) while remaining backward-compatible with `master_prompt`.
3. **Template Canvas & Export (`marketing_poster_sheet.dart`):**
   * Fetch remote template JSONB layouts (normalized `0.0–1.0` boxes) and render 60fps interactive preview in Flutter (`CustomPainter` / `InteractiveViewer`), calling backend Pillow export for final high-res PNG/PDF.
4. **Background Resilience:**
   * Keep Dio retry interceptor (reusing the same `idempotency_key` on network retry so user is never double-charged).
   * Add **Supabase Realtime / FCM Push Notification** listener so if user backgrounds the app during a 20s+ HD/Face-Lock generation, the result appears reliably when they return.




