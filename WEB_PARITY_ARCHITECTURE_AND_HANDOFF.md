# CraftAI Studio — Web Parity Architecture & Developer Handoff

> **Purpose:** Complete context, live backend/Supabase contracts, UI/UX standards, and production-hardening rules for bringing **CraftAI Studio Web** to 100% parity with **CraftAI Studio Mobile** and the **Oracle + Supabase** backend.
> **Audience:** Web Developer & AI Coding Agent (Antigravity). Follow every contract and guardrail below strictly — do not invent new tables, bypass RPCs, or duplicate backend logic on the client.

---

## 1. Live Infrastructure & Single Source of Truth

| Component | Endpoint / Identifier | Notes |
|---|---|---|
| **Backend API Gateway** | `http://130.210.0.250/api/v1` | FastAPI on Oracle Cloud VM (`ai_craft-backend-1`). Health: `GET /health` |
| **Supabase Project** | `https://bdlampyrpgfxnercuuae.supabase.co` | Shared Auth, Postgres, RLS, RPCs, and Storage |
| **Public Storage Bucket** | `user_generations` | Public CDN-cached (`cache-control: 31536000`). Use public URLs, not signed URLs, for feed/library images |

### 1.1 Web Environment Variables (Public Only)
> [!CAUTION]
> **Never** put `SUPABASE_SERVICE_ROLE_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, or `AES_SECRET_KEY` in the Web frontend. Only use these 3 public values:
```env
NEXT_PUBLIC_SUPABASE_URL=https://bdlampyrpgfxnercuuae.supabase.co
NEXT_PUBLIC_SUPABASE_ANON_KEY=<public-anon-key-only>
NEXT_PUBLIC_API_BASE_URL=http://130.210.0.250/api/v1
```

---

## 2. Live Supabase Schema & RPC Contracts (Already Deployed)

Do **not** re-implement counters or mutations with raw client `.update()` calls where an RPC exists.

### 2.1 Explore Feed (`public.explore_prompts` & `public.artworks`)
- **Key Columns on `explore_prompts`:**
  `id`, `author_id`, `title`, `author_name`, `author_handle`, `author_avatar`, `preview_url`, `preview_image_url`, `image_url`, `category`, `masked_summary`, `masked_prompt_summary`, `prompt`, `model_used`, `aspect_ratio`, `dimensions`, `seed`, `tool_applied`, `base_remix_fee`, `author_royalty_cut`, `likes_count`, `remixes_count`, `total_remixes`, `downloads_count`, `is_marketplace_public`, `is_trending`, `created_at`.
- **Per-User Like Hydration (CRITICAL):**
  - When loading `explore_prompts` for a signed-in user (`uid`), query `public.prompt_likes`:
    ```sql
    SELECT prompt_id FROM public.prompt_likes WHERE user_id = :uid AND prompt_id IN (:page_ids)
    ```
  - Merge `is_liked = true` onto matching cards in client state.

### 2.2 Per-User Likes (`public.prompt_likes` + `toggle_prompt_like` RPC)
- **Table:** `public.prompt_likes (user_id UUID, prompt_id UUID, created_at TIMESTAMPTZ)` with composite PK `(user_id, prompt_id)` and RLS (`auth.uid() = user_id` for `SELECT`/`INSERT`/`DELETE`).
- **RPC:** `toggle_prompt_like(prompt_id UUID, is_liked BOOLEAN) RETURNS INT` (`SECURITY DEFINER`).
  - Uses `auth.uid()` server-side, inserts/deletes in `prompt_likes`, and **only** increments/decrements `explore_prompts.likes_count` and `artworks.likes_count` when a row actually changed (prevents double-tap / duplicate increment bugs).
  - **Web Rule:** Always call `supabase.rpc('toggle_prompt_like', { prompt_id, is_liked })`. Never directly update `explore_prompts.likes_count` from the browser.

### 2.3 Download Counter (`increment_prompt_download` RPC)
- **RPC:** `increment_prompt_download(prompt_id UUID) RETURNS INT` (`SECURITY DEFINER`).
- Call this whenever a user downloads an Explore creation.

### 2.4 Library (`public.jobs`) & Collections (`collections`, `collection_items`)
- **`jobs` table:** Uses `preview_image_url` / `master_image_url` (never `master_url` — that column does not exist).
- **`collections` & `collection_items`:** Persist user-created collections and saved post/job IDs per `user_id`.

### 2.5 Wallets & Credits (`public.wallets`)
- **Columns:** `user_id`, `free_daily_balance` (starter 500.0), `purchased_balance`, `earned_royalty_balance`, `total_generations`, `total_royalties_earned`, `updated_at`.
- **Important:** Backend `deduct_user_credits` deducts from `free_daily_balance + purchased_balance` (authoritative on backend — never trust client-side credit math).

---

## 3. Backend Gateway Endpoints (Must-Use Contracts)

### 3.1 Reference Photo Upload (`POST /api/v1/prompt-engineering/upload-reference`)
- **Why Web MUST use this endpoint (never direct Supabase upload):**
  - Enforces **10 MB** hard ceiling (`413` if exceeded) and binary/blank-image validation.
  - Normalizes EXIF orientation, downscales to max **`1280px`**, and compresses to **`JPEG (quality=85)`** (~95% Supabase Storage & Egress savings).
  - Uploads to `user_generations/reference-images/`.
  - `PrivacyService.purge_reference_images` automatically deletes the file **30 seconds** after generation dispatch, and `cleanup_old_references` wipes abandoned uploads after **30 minutes**.

### 3.2 Basic Mode Video Composition (`POST /api/v1/tools/compose-video`)
- **Why Web MUST use this endpoint (no browser/device FFmpeg):**
  - Mobile & Web never run FFmpeg client-side (avoids iOS/Android hardware codec mismatches and heavy browser `ffmpeg.wasm` memory crashes).
  - Accepts multipart `video` (`.mp4`) + `overlay` (transparent `.png` containing user photo + text layers), composites server-side via Oracle VM `ffmpeg` (guarded by `_COMPOSE_VIDEO_SEMAPHORE = Semaphore(2)`), and returns the final MP4.
  - Note: For **Basic Mode** `Create Video` / `Text & Image`, render the photo + text overlay to a transparent PNG on an HTML5 `<canvas>` (just like Mobile `RepaintBoundary` -> PNG) and `POST` it with the template video to `/api/v1/tools/compose-video`.

### 3.3 Generation & Discovery
- `POST /api/v1/prompt-engineering/generation/dispatch` — Async generation dispatch (local CPU SDXL is disabled; runs via configured cloud providers).
- `GET /api/v1/explore/similar/{cardId}` — Vector-similar creations for Post Details.
- `POST /api/v1/auth/signout` & `DELETE /api/v1/auth/account` — Session sign-out notification and full account deletion cascade.

---

## 4. Mandatory Product, UI/UX & Loophole Rules

These rules fix real bugs and loopholes discovered during Mobile QA and Production Audits. **All of them must be implemented on Web:**

### 4.1 Guest Mode, Auth Gate & Session Isolation
1. **Guest Browsing:** Users can skip Sign-in (`Skip` link placed cleanly below `Create account`, matching theme) and browse Explore.
2. **Auth Gate (`GuestAuthGate`):** Gate **Like**, **Save**, **Generate / Remix**, **Publish**, and **Profile** behind a clean Sign-in prompt/modal that routes to Login.
3. **Zero State Leakage on Sign-Out / Account Switch:**
   - On **Sign-In:** Immediately hydrate `prompt_likes`, `collections`, `library`, and `wallets` for the new user.
   - On **Sign-Out / Account Switch:** Immediately **clear** all in-memory/localStorage user state (`likedIds`, `exploreCards[*].isLiked`, `collections`, `library`, `wallet`) so User A's liked hearts or creations never appear for Guest or User B.
4. **Auth Deep-Link / Email Verification Landing:** Ensure email confirmation redirects land on a clear verified confirmation view (never a blank screen).

### 4.2 Explore Feed & Post Details Parity
1. **Unified Action Pipeline:** Both the **card action/hover/context menu** (`Save`, `Like`, `Generate`) and the **full-screen Post Details view** must call the exact same `handlePostAction` handler.
2. **Like Visuals:** When liked, show a filled pink heart (`#FF4D6D` / brand pink) on both the card menu/badge and Post Details button.
3. **Real Counts Only:** Display exact counts from Supabase (`< 10000` shown as exact integers; never hardcode fake likes/remixes).
4. **Search & Filter UX:**
   - Show a loading indicator while filtered results load — never flash a "Clear filter" empty state before the query finishes.
   - Pressing `Enter`/Search or clicking non-dismiss areas when search results are visible must **not** close the search view or navigate back to Home.
   - Remove redundant `"View All"` links if the feed already loads inline; keep naming consistent (`Explore`).

### 4.3 Publish Creation Guardrails (`Library -> Explore`)
When a user publishes a creation from Library to Explore:
1. **Cloud URL Check:** Only allow `http://` or `https://` URLs (reject empty or local blob/file paths).
2. **Duplicate Publish Guard:** Query `explore_prompts` (`author_id = user.id` AND `preview_image_url = url`) before inserting. If found, show `"Already Published"` and abort.
3. **Accurate Initial Metadata:** Insert `likes_count: 0`, `remixes_count: 0`, `total_remixes: 0` (never hardcoded `1`!), and use the user's real `avatar_url` (never a hardcoded placeholder photo).
4. **Mirror to `artworks`:** Insert into `public.artworks` using the **same `id`** returned from `explore_prompts` so Web & Mobile stay synced.

### 4.4 Async Generation, Basic Mode & AI Tools UX
1. **Basic Mode vs Pro Mode Parity:**
   - Support switching between **Basic Mode** (`Explore`/`Home`, `Library`, `Create Image`, `Create Video`, `Suggestions`, `Theme style` — changing mode must immediately update the active page) and **Pro Mode** (`Explore`, `Studio`, `AI Tools`, `Library`, `Profile`).
   - In Basic Mode `Create Video`, composite text/photo overlays via `POST /api/v1/tools/compose-video` (server-side FFmpeg) so output is an actual `.mp4` video, not a static image.
   - Keep Basic Mode Face Swap hidden/disabled with a clean availability notice (requires paid key).
2. **Non-Blocking Background Generation:** Users must be able to navigate away from Studio/Tools while a job is running; show an in-app toast/notification when it finishes and save to Library.
3. **Tool Isolation:** A running job in Studio must not lock or show a `"Generating..."` spinner on unrelated AI Tools buttons.

### 4.5 Visual Design System & Component Uniformity
- **Theme:** Dark glassmorphism (`#0A0A0C` background, translucent glass cards, `BrandPill` purple → pink → orange gradient for primary CTAs).
- **Buttons:** Consistent pill shape (`border-radius: 9999px`) and uniform height/footer spacing across all primary/secondary actions, modals, and error popups (`Retry` / `Dismiss` must also be rounded pills).
- **Unified Back Button:** Bold rounded-cap left arrow (`18.56 × 15.18` proportion) inside a circular dark-glass button across all subpages.
- **Sign-Out Confirmation Modal:** Clicking `Sign Out` must open a confirmation modal/sheet (`Sign out?` + *"You will need to sign in again to access your creations and credits."* + gradient `Sign Out` button + dark `Cancel` button) rather than signing out immediately.
- **Legal Pages:** Privacy Policy, Terms of Service, and Refund Policy styled with the same dark glass theme.

### 4.6 Localization (`en`, `hi`, `pa`, `ur`) & Urdu Input Safety
1. **4-Locale Parity:** Support English (`en`), Hindi (`hi`), Punjabi (`pa`), and Urdu (`ur`) across all UI labels, buttons, validation messages, and **`input` / `textarea` placeholders (`hintText`)**.
2. **Natural Copy (Not Literal Translation):** Use everyday spoken terms familiar to Indian/Pakistani users (avoid robotic literal words; keep familiar terms like `AI`, `Studio`, `Explore`, `Photo`, `Video`, `Remix` clear and natural).
3. **Urdu (`ur`) Cursor Fix (CRITICAL):** Do **not** flip `<input>` / `<textarea>` or app navigation to `dir="rtl"` globally when Urdu is selected — keep `dir="ltr"` on inputs and core layout so typing English emails, passwords, search queries, and AI prompts never causes backwards cursor movement.

### 4.7 Permissions, Browser Capabilities & Access Control
1. **Photo Upload (No intrusive permission prompt):** Use standard user-initiated `<input type="file" accept="image/jpeg,image/png,image/heic,image/webp">`, validate `<= 10 MB` and valid image MIME/bytes client-side, then upload via `POST /api/v1/prompt-engineering/upload-reference`. If optional Web Camera capture (`getUserMedia`) is offered, require HTTPS and gracefully fall back to file picker on `NotAllowedError` / `NotFoundError`.
2. **Downloads (`Save` / `Download`):** Fetch asset as `Blob` and trigger `<a download>` (or fallback open in new tab if browser blocks), then call `increment_prompt_download(prompt_id)`. Handle offline/CORS/network failures with a clean rounded-pill error toast.
3. **Share & Clipboard:** Feature-detect `navigator.share` (mobile browsers) and `navigator.clipboard.writeText` with graceful fallback UI (e.g. copy-link modal) on unsupported desktop browsers.
4. **Data & Route Authorization:** Rely on Supabase Auth JWT + Postgres RLS (`auth.uid() = user_id` on `jobs`, `collections`, `collection_items`, `prompt_likes`, `explore_prompts`) and `GuestAuthGate` on UI actions — never bypass RLS or trust client-only checks for credits/ownership.

---

## 5. Execution Checklist for Web Developer / Antigravity Agent

1. **Audit Existing Web Repo First:**
   - Map current routes, Supabase client calls, API client base URL (`130.210.0.250/api/v1`), and state stores.
   - Check if any direct `explore_prompts.likes_count` updates, missing `prompt_likes` hydration, or uncleaned sign-out states exist.
2. **Wire Backend & Supabase Contracts:**
   - Switch Likes to `toggle_prompt_like` RPC + `prompt_likes` hydration.
   - Switch Downloads to `increment_prompt_download` RPC.
   - Route reference image uploads through `/api/v1/prompt-engineering/upload-reference`.
   - Add duplicate-publish & HTTPS checks on Publish.
3. **Implement UI/UX & Localization Parity:**
   - Guest mode + `GuestAuthGate`, Sign-out confirmation modal, uniform rounded pill buttons, unified back button, non-blocking generation notifications.
   - Add/sync `en`, `hi`, `pa`, `ur` translation JSONs (including all placeholders) with `dir="ltr"` input protection for Urdu.
4. **Verify End-to-End Before Merge:**
   - Guest browse → Gate on Like/Save/Generate → Sign in → Like persists across page reload → Unlike decrements cleanly → Publish duplicate blocked → Sign out clears liked hearts → Urdu language keeps normal input cursor movement.

---

## 6. QA-Verified Edge Cases & Bug Prevention Matrix

Every item below was a real bug caught by QA or production audit on Mobile/Backend. **Web must handle all of these from day one:**

### 6.1 Auth, Sign-Up & Session Edge Cases
- **Sign-Up → Existing User → Sign-In:** Switching from Sign-Up ("user already exists") to Sign-In must clear stale field validation errors on Email/Password.
- **Short Password Hint:** Use `"Minimum 6 characters"` (localized) so hint text never truncates inside inputs.
- **Skip Placement:** Place `Skip` below `Create account` styled to match the dark theme.
- **Email Verification Landing:** Confirmation link callback must render a clear `"Email Verified!"` confirmation screen (never a blank page).
- **Sign-Out Cleanup:** Clear all user-scoped state (`likedIds`, `collections`, `library`, `wallet`) and form state cleanly on Sign-Out.

### 6.2 Explore, Search, Filters & Preferences
- **No Premature "Clear Filter" Flash:** Show a loading spinner while Category/Model filters are fetching; only show `"Clear filter"` if the completed response is empty.
- **Search Stability:** Pressing `Enter`/Search or clicking non-dismiss areas when search results are visible must **not** close Search or navigate back to Home.
- **Empty Category/Suggestions:** When a category (e.g. `Pre-Wedding` — keep proper hyphenation) has no templates, hide the `"Suggestions"` heading and show a clean empty message without stray quotes.
- **Preference Tile Isolation:** Toggling one preference/religion chip (e.g. `Christian`) must update **only** that item's state, never all tiles.
- **Immediate Mode Switch:** Toggling Basic ↔ Pro mode must immediately re-render the active view without requiring a second click.
- **Consistent Naming:** Use `Explore` consistently across modes; avoid redundant `"View All"` links.

### 6.3 Studio, Remix Lab & Error Handling
- **Active Job Restoration & Tool Isolation:** Returning to Studio/Create while a job is running must restore the active prompt & progress; other AI Tools must stay independent (no global `"Working..."` lock across unrelated tools).
- **API Key / Rate-Limit Resilience:** Invalid or quota-exhausted AI provider keys (OpenRouter/Gemini/Claude/GPT) must return clean, actionable error popups — never hang indefinitely or leak raw errors.
- **Error Modal & Remix Lab Button Geometry:** `Retry` / `Dismiss` buttons on `"Service temporarily unavailable"` popups, `Generate remix`, and buttons under `"Composition anchor locked"` must all use uniform rounded pill shapes and standard button heights.

### 6.4 Visual Polish & Low-Spec Device Performance
- **Clipped Hover/Press Effects:** Profile/Settings menu items must clip ripple/hover highlights cleanly inside their rounded card containers.
- **Unclipped Back Button:** Ensure the circular dark-glass Back button (`18.56 × 15.18` bold left arrow) is never clipped at top/bottom on small screens.
- **Smooth Scrolling:** Lazy-load images, avoid expensive `backdrop-filter: blur()` on every scrolling masonry card, and leverage Supabase public CDN URLs (`cache-control: 31536000`).
