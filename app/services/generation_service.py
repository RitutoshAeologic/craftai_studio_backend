import io
import os
import re
import time
import uuid
import asyncio
import ipaddress
from urllib.parse import urlparse
import httpx
from PIL import Image
from typing import List, Dict, Any, Optional, Tuple
from app.infrastructure.clients.factory import LLMClientFactory
from app.services.config_service import ConfigService
from app.infrastructure.clients.base import IDiffusionGateway, IDiffusionEngine, IVisionClient, IFaceLockEngine, ICloudDiffusionEngine
from app.infrastructure.clients.diffusion_factory import DiffusionStrategyFactory
from app.infrastructure.clients.vision_factory import VisionClientFactory
from app.infrastructure.storage.storage_provider import IStorageProvider, StorageFactory
from app.infrastructure.clients.gemini_client import GeminiVisionClient
from app.infrastructure.clients.huggingface_client import HuggingFaceClient
from app.infrastructure.clients.diffusion_engine import CompositeDiffusionEngine
from fastapi import HTTPException
from app.infrastructure.clients.cloudflare_client import CloudflareAIClient
from app.infrastructure.clients.local_diffusion_client import LocalDiffusionClient
from app.infrastructure.clients.provider_registry import ModelRouter, ModelUnavailableError
from app.infrastructure.storage.task_store import ITaskStore
from app.schemas.generation import GenerationDispatchRequest, GenerationDispatchResponse, GenerationStatusResponse
from app.services.wallet_service import IWalletService, SupabaseWalletService
from app.services.classification_service import CategoryClassifier
from app.core.supabase_client import get_supabase_admin
from app.core.logging import logger
from app.services.moderation_service import ModerationService

class GenerationService:
    def __init__(
        self,
        diffusion_gateway: IDiffusionGateway,
        task_store: ITaskStore,
        gemini_vision: Optional[IVisionClient] = None,
        hf_client: Optional[HuggingFaceClient] = None,
        diffusion_engine: Optional[IDiffusionEngine] = None,
        wallet_service: Optional[IWalletService] = None,
        facelock_engine: Optional[IFaceLockEngine] = None,
        cloud_diffusion: Optional[ICloudDiffusionEngine] = None,
        storage_provider: Optional[IStorageProvider] = None,
        cloudflare_client: Optional[CloudflareAIClient] = None,
        local_diffusion: Optional[LocalDiffusionClient] = None,
        model_router: Optional[ModelRouter] = None
    ):
        self.diffusion_gateway = diffusion_gateway
        self.task_store = task_store
        self.gemini_vision = gemini_vision or VisionClientFactory.get_vision_client()
        self.hf_client = hf_client or HuggingFaceClient()
        self.diffusion_engine = diffusion_engine or CompositeDiffusionEngine(hf_client=self.hf_client)
        self.wallet_service = wallet_service or SupabaseWalletService()
        self.facelock_engine = facelock_engine or DiffusionStrategyFactory.get_facelock_engine()
        self.cloud_diffusion = cloud_diffusion or DiffusionStrategyFactory.get_cloud_diffusion_engine()
        self.storage_provider = storage_provider or StorageFactory.get_storage_provider()
        self.cloudflare_client = cloudflare_client or CloudflareAIClient()
        self.local_diffusion = local_diffusion or LocalDiffusionClient()
        self.model_router = model_router or ModelRouter()

    @staticmethod
    def _create_webp_preview(
        image_bytes: bytes, max_dim: int = 1024, quality: int = 85
    ) -> Optional[bytes]:
        """Creates a lightweight WebP preview (~100-200KB) without touching the full-res master."""
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                if img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGB")
                if max(img.size) > max_dim:
                    img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="WEBP", quality=quality, method=4)
                webp_bytes = buf.getvalue()
                return webp_bytes if len(webp_bytes) < len(image_bytes) else None
        except Exception as e:
            logger.debug(f"[Preview] WebP compression skipped: {e}")
            return None

    async def _upload_preview_and_master(
        self, image_bytes: bytes, file_prefix: str = "gen"
    ) -> Tuple[Optional[str], Optional[str]]:
        """Uploads full-res PNG master and lightweight WebP preview in parallel."""
        webp_bytes = await asyncio.to_thread(self._create_webp_preview, image_bytes)
        if not webp_bytes:
            url = await self.storage_provider.upload(
                image_bytes,
                folder="user_generations",
                file_prefix=file_prefix,
                ext="png",
                content_type="image/png",
            )
            return url, url

        preview_url, master_url = await asyncio.gather(
            self.storage_provider.upload(
                webp_bytes,
                folder="user_generations",
                file_prefix=f"{file_prefix}_preview",
                ext="webp",
                content_type="image/webp",
            ),
            self.storage_provider.upload(
                image_bytes,
                folder="user_generations",
                file_prefix=f"{file_prefix}_master",
                ext="png",
                content_type="image/png",
            ),
        )
        return preview_url or master_url, master_url or preview_url

    async def _upload_to_supabase_storage(self, image_bytes: bytes, file_prefix: str = "gen") -> Optional[str]:
        """Delegates asset upload to active IStorageProvider (returns preview URL)."""
        preview_url, _ = await self._upload_preview_and_master(image_bytes, file_prefix=file_prefix)
        return preview_url

    async def _save_local_media_fallback(self, image_bytes: bytes, task_id: str) -> Optional[str]:
        """Saves generated bytes to local disk storage for offline/dev serving when Supabase Storage is unconfigured."""
        try:
            from pathlib import Path
            storage_dir = Path(__file__).resolve().parent.parent.parent / "storage" / "generations"
            storage_dir.mkdir(parents=True, exist_ok=True)
            file_path = storage_dir / f"{task_id}.png"
            with open(file_path, "wb") as f:
                f.write(image_bytes)
            logger.info(f"[Local Media] Saved offline fallback image to {file_path}")
            return f"/api/v1/media/{task_id}.png"
        except Exception as err:
            logger.error(f"[Local Media] Failed to save local fallback: {err}")
            return None

    def _optimize_prompt_for_diffusion(self, raw_prompt: str) -> str:
        """
        Cleans markdown formatting, removes noisy bullet syntax, prevents duplicate entity
        and extra-head hallucinations, and distills multi-paragraph LLM recipes
        into a high-impact, single-subject photographic prompt within the optimal diffusion token budget.
        """
        p = raw_prompt.strip()
        # 1. Strip markdown asterisks and bold/italic markers
        p = re.sub(r'\*\*(.*?)\*\*', r'\1', p)
        p = re.sub(r'__([^_]+)__', r'\1', p)

        # 2. Check if this is a structured LLM multi-section recipe (e.g. "Subject and attire:", "Office environment:")
        section_pattern = r'(subject\s+and\s+attire|coding\s+setup|office\s+environment|photography\s+and\s+composition|visual\s+style)\s*:\s*'
        if re.search(section_pattern, p, re.IGNORECASE):
            parts = re.split(section_pattern, p, flags=re.IGNORECASE)
            intro = parts[0].strip() if parts else ''
            intro = re.sub(r'^(create\s+(an?\s+)?.*?photograph\s+of\s+)', '', intro, flags=re.IGNORECASE).strip()
            intro = re.sub(r'^(a\s+)', '', intro, flags=re.IGNORECASE).strip()
            intro = re.sub(r'\.\s*$', '', intro)

            details = []
            for i in range(1, len(parts), 2):
                sec_body = parts[i+1].strip() if i+1 < len(parts) else ''
                sentences = re.split(r'[.\n]', sec_body)
                if sentences and sentences[0].strip():
                    s_clean = re.sub(r'\b(a\s+)?(young\s+)?(software\s+|flutter\s+)?developer\b', '', sentences[0], flags=re.IGNORECASE).strip()
                    s_clean = re.sub(r'^sitting\s+at\s+his\s+desk\s+(wearing\s+)?', 'wearing ', s_clean, flags=re.IGNORECASE).strip()
                    s_clean = re.sub(r'bare\s+right\s+wrist', '', s_clean, flags=re.IGNORECASE).strip()
                    if s_clean and len(s_clean) > 3:
                        details.append(s_clean)

            distilled = f"Solo {intro}, " + ", ".join(details[:3]) if intro else ", ".join(details[:4])
            p = distilled

        # 3. Prevent dual watch / symmetric wrist accessory hallucinations:
        # Avoid saying 'bare right wrist' (which injects another wrist token)
        p = re.sub(r'a single elegant wristwatch on left wrist only,\s*bare right wrist', 'smartwatch on left wrist', p, flags=re.IGNORECASE)
        p = re.sub(r'bare\s+right\s+wrist', '', p, flags=re.IGNORECASE)
        if re.search(r'\b(watch|wristwatch|timepiece)\b', p, re.IGNORECASE):
            if not re.search(r'(on\s+left\s+wrist|single\s+watch)', p, re.IGNORECASE):
                p = re.sub(
                    r'\b(a\s+)?(premium\s+|luxury\s+|stylish\s+|elegant\s+)?(wrist)?watch\b',
                    r'smartwatch on left wrist',
                    p, count=1, flags=re.IGNORECASE
                )

        # 4. Clean whitespace & punctuation while preserving rich visual descriptors
        p = re.sub(r'\s+', ' ', p).strip()
        p = re.sub(r',\s*,+', ',', p).strip(' ,.')

        # Strip generic prompt prefixes if present
        p = re.sub(r'^(create\s+(an?\s+)?.*?photograph\s+of\s+)', '', p, flags=re.IGNORECASE).strip()

        # Keep prompt within FLUX T5-XXL optimal budget (~1800 characters max)
        if len(p) > 1800:
            p = p[:1800].rsplit(' ', 1)[0]

        return p

    _INFLIGHT_IDEMPOTENCY_LOCKS: Dict[str, asyncio.Lock] = {}

    @staticmethod
    def _is_safe_external_url(url: Optional[str]) -> bool:
        if not url:
            return False
        try:
            parsed = urlparse(url.strip())
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                return False
            host = parsed.hostname.lower()
            if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or host.endswith(".local"):
                return False
            try:
                ip = ipaddress.ip_address(host)
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                    return False
            except ValueError:
                pass  # Domain name, not raw IP
            return True
        except Exception:
            return False

    async def dispatch(self, req: GenerationDispatchRequest, user_id: Optional[str] = None) -> GenerationDispatchResponse:
        t_start = time.time()
        ModerationService.assert_all_safe([
            ("generation prompt", req.prompt),
            ("edit instruction", req.edit_instruction),
        ])
        req.negative_prompt = ModerationService.inject_safety_negative_prompt(req.negative_prompt)
        task_id = req.task_id if req.task_id else f"gen_{os.urandom(4).hex()}"

        # Resolve server-side unmasked template prompt if client sent a masked/short remix prompt
        if req.remixed_from_prompt_id and (
            "[Secret Recipe Encrypted]" in (req.prompt or "")
            or len((req.prompt or "").strip()) < 100
        ):
            try:
                admin = get_supabase_admin()
                card_res = (
                    admin.table("explore_prompts")
                    .select("masked_prompt_summary, title")
                    .eq("id", req.remixed_from_prompt_id)
                    .limit(1)
                    .execute()
                )
                if card_res.data:
                    row = card_res.data[0]
                    server_prompt = (row.get("masked_prompt_summary") or row.get("title") or "").strip()
                    if server_prompt:
                        if "ABSOLUTE LOCK" in (req.prompt or ""):
                            req.prompt = f"DO NOT CHANGE THE HUMAN SUBJECT. HUMAN SUBJECT — ABSOLUTE LOCK. {server_prompt}"
                        else:
                            req.prompt = server_prompt
                        logger.info(f"[Remix] Resolved server prompt for template {req.remixed_from_prompt_id}")
            except Exception as e:
                logger.debug(f"[Remix] Template prompt server lookup skipped: {e}")

        # Preserve Selfie Face-Lock on Trending Remix; only treat as style-anchor if explicitly style_only
        if req.remixed_from_prompt_id and not req.anchor_image_url and req.face_reference_urls:
            is_style_only = bool((req.structured_metadata or {}).get("style_only"))
            if is_style_only:
                req.anchor_image_url = req.face_reference_urls[0]
                req.face_reference_urls = None

        has_face_lock = bool(req.face_reference_urls and len(req.face_reference_urls) > 0) or bool(req.character_id)
        ref_url = req.face_reference_urls[0] if (req.face_reference_urls and len(req.face_reference_urls) > 0) else None
        is_explicit_facelock_model = "pulid" in (req.model or "").lower() or "facelock" in (req.model or "").lower()
        is_edit_request = bool(req.edit_instruction) or (
            ref_url and (
                "seamless modification into" in req.prompt.lower()
                or ("generations/" in ref_url and not req.remixed_from_prompt_id and not is_explicit_facelock_model)
            )
        )
        resolved_task = "image_edit" if (is_edit_request and ref_url) else ("face_lock_remix" if (has_face_lock and ref_url) else "text_to_image")

        # 1. Resolve model BEFORE deducting credits so invalid/unavailable models never charge the user
        try:
            resolved_model_cfg, is_fallback_used = self.model_router.resolve_model(
                requested_model=req.model,
                task=resolved_task,
                quality=req.quality or "standard",
            )
        except ModelUnavailableError as e:
            raise HTTPException(status_code=400, detail=str(e))

        active_provider_key = (resolved_model_cfg.get("provider_key") or "local").lower()
        active_model_key = resolved_model_cfg.get("model_key") or "local_sdxl"
        cost = float(resolved_model_cfg.get("credit_cost") or (3.0 if has_face_lock else 2.0))

        # 1.5 Idempotency Short-Circuit (serialized per user+key so concurrent double-taps wait & share result)
        idem_lock: Optional[asyncio.Lock] = None
        if req.idempotency_key and user_id and user_id != "00000000-0000-0000-0000-000000000000":
            lock_key = f"{user_id}:{req.idempotency_key}"
            idem_lock = self._INFLIGHT_IDEMPOTENCY_LOCKS.setdefault(lock_key, asyncio.Lock())
            await idem_lock.acquire()

        try:
            if req.idempotency_key and user_id and user_id != "00000000-0000-0000-0000-000000000000":
                try:
                    admin = get_supabase_admin()
                    existing_res = (
                        admin.table("jobs")
                        .select("job_id, status, preview_url, preview_image_url, master_image_url, model_used, metadata")
                        .eq("user_id", user_id)
                        .eq("idempotency_key", req.idempotency_key)
                        .limit(1)
                        .execute()
                    )
                    if existing_res.data:
                        row = existing_res.data[0]
                        existing_url = (
                            row.get("output_url")
                            or row.get("image_url")
                            or row.get("preview_image_url")
                            or row.get("preview_url")
                        )
                        if existing_url:
                            logger.info(f"[Idempotency] Returning existing job {row.get('job_id')} for key {req.idempotency_key}")
                            return GenerationDispatchResponse(
                                task_id=row.get("job_id") or task_id,
                                tier=f"Cached Idempotent ({row.get('model_used') or active_model_key})",
                                status="ready",
                                estimated_seconds=1,
                                direct_image_url=existing_url,
                                category=(row.get("metadata") or {}).get("category", "General"),
                            )
                except Exception as idem_err:
                    logger.debug(f"[Idempotency] Lookup skipped (pending migration 010): {idem_err}")

            # 2. Reserve credits atomically & enforce insufficient-balance rejection
            reserved_credits = False
            if user_id:
                if hasattr(self.wallet_service, "reserve_credits"):
                    wallet_res = await self.wallet_service.reserve_credits(
                        user_id=user_id,
                        amount=cost,
                        task_id=task_id,
                        idempotency_key=req.idempotency_key,
                    )
                else:
                    wallet_res = await self.wallet_service.deduct_credits(
                        user_id=user_id,
                        amount=cost,
                        task_id=task_id,
                        reason="image_generation",
                    )
                if not wallet_res.get("success", True):
                    raise HTTPException(status_code=402, detail=wallet_res.get("error", "Insufficient credits"))
                reserved_credits = True

            try:
                return await self._execute_reserved_generation(
                    req=req,
                    user_id=user_id,
                    task_id=task_id,
                    cost=cost,
                    ref_url=ref_url,
                    has_face_lock=has_face_lock,
                    is_edit_request=is_edit_request,
                    active_provider_key=active_provider_key,
                    active_model_key=active_model_key,
                    resolved_task=resolved_task,
                    t_start=t_start,
                )
            except Exception:
                if reserved_credits and user_id and user_id != "00000000-0000-0000-0000-000000000000":
                    if hasattr(self.wallet_service, "settle_or_refund"):
                        await self.wallet_service.settle_or_refund(
                            user_id=user_id,
                            task_id=task_id,
                            reserved_amount=cost,
                            actual_cost=0.0,
                            status="failed",
                        )
                raise
        finally:
            if idem_lock is not None and idem_lock.locked():
                idem_lock.release()

    async def _execute_reserved_generation(
        self,
        *,
        req: GenerationDispatchRequest,
        user_id: Optional[str],
        task_id: str,
        cost: float,
        ref_url: Optional[str],
        has_face_lock: bool,
        is_edit_request: bool,
        active_provider_key: str,
        active_model_key: str,
        resolved_task: str,
        t_start: float,
    ) -> GenerationDispatchResponse:

        raw_dispatch_prompt = req.prompt
        # Skip LLM enhancement if user already supplied a detailed prompt (> 15 words) or curated template
        is_already_detailed = len(raw_dispatch_prompt.split()) > 15
        if req.enhance_prompt and not req.remixed_from_prompt_id and not is_edit_request and not is_already_detailed:
            try:
                llm_cfg = ConfigService.get_llm_config()
                clients = LLMClientFactory().get_fallback_chain(None, llm_cfg)
                for llm_client in clients:
                    try:
                        expanded = await asyncio.wait_for(
                            llm_client.expand_prompt(raw_dispatch_prompt),
                            timeout=4.5,
                        )
                        if isinstance(expanded, dict) and expanded.get("master_prompt"):
                            raw_dispatch_prompt = str(expanded["master_prompt"])
                            logger.info(f"[Enhance-Prompt] Enhanced prompt via {llm_client.__class__.__name__}")
                            break
                    except Exception:
                        continue
            except Exception as enh_err:
                logger.warning(f"[Enhance-Prompt] Skipped enhancement ({enh_err}); using raw prompt")

        effective_prompt = self._optimize_prompt_for_diffusion(raw_dispatch_prompt)

        # ── 1. Multimodal Facial Identity Conditioning ────────────────────────
        extracted_face_tokens = None
        if ref_url and self._is_safe_external_url(ref_url):
            try:
                logger.info(f"[Face-Lock] Downloading reference selfie for facial conditioning: {ref_url}")
                async with httpx.AsyncClient(timeout=10.0) as client:
                    img_resp = await client.get(ref_url)
                    if img_resp.status_code == 200:
                        mime = img_resp.headers.get("content-type", "image/png").split(";")[0]
                        extracted_face_tokens = await self.gemini_vision.extract_facial_identity(
                            img_resp.content, mime_type=mime
                        )
                    else:
                        logger.warning(f"[Face-Lock] Reference photo download returned HTTP {img_resp.status_code}")
            except Exception as e:
                logger.error(f"[Face-Lock] Error extracting facial identity: {e}")
        elif ref_url:
            logger.warning(f"[SSRF Guard] Blocked unsafe reference URL: {ref_url}")
            ref_url = None

        if extracted_face_tokens:
            low_tokens = extracted_face_tokens.strip().lower()
            refusal_markers = (
                "i cannot",
                "i can't",
                "i am sorry",
                "i'm sorry",
                "cannot process",
                "does not contain",
                "no human face",
                "unable to",
                "as an ai",
            )
            if any(m in low_tokens for m in refusal_markers):
                logger.warning(
                    f"[Face-Lock] Ignoring vision refusal text: {extracted_face_tokens[:120]}"
                )
                extracted_face_tokens = None

        if extracted_face_tokens:
            cleaned = re.sub(r'^(using\s+(my\s+)?(uploaded\s+)?photo(\s*,)?\s*)', '', effective_prompt, flags=re.IGNORECASE)
            cleaned = re.sub(r'preserve\s+my\s+identity(\s*,)?\s*', '', cleaned, flags=re.IGNORECASE)
            effective_prompt = f"Portrait of a {extracted_face_tokens}, {cleaned.strip()}"
            logger.info(f"[Face-Lock] Synthesized identity-conditioned prompt: {effective_prompt[:150]}...")

        # ── 1.5 Anchor Image Visual Style Conditioning (General Artworks) ─────
        if req.anchor_image_url and not extracted_face_tokens:
            logger.info(f"[Remix-Anchor] Anchored visual style from: {req.anchor_image_url}")
            if "remix" not in effective_prompt.lower() and "style" not in effective_prompt.lower():
                effective_prompt = f"{effective_prompt}, visually anchored composition, coherent aesthetic, masterpiece, 8k"

        # ── 2. Route Generation Engine ─────────────────────────────────────────
        direct_url = None
        master_url = None
        async def _store_generated(raw_bytes: bytes, prefix: str, allow_local: bool = True) -> Optional[str]:
            nonlocal master_url
            from app.api.v1.endpoints.auth import is_user_deleted
            if is_user_deleted(user_id):
                logger.info(f"[Generation] Aborting storage upload for deleted user {user_id}")
                return None
            p_url, m_url = await self._upload_preview_and_master(raw_bytes, file_prefix=prefix)
            if not p_url and allow_local:
                p_url = await self._save_local_media_fallback(raw_bytes, task_id)
                m_url = p_url
            master_url = m_url or p_url
            return p_url
        requested_model = (req.model or "flux").lower()
        is_sdxl = any(k in requested_model for k in ("sdxl", "lightning", "realvis"))
        tier_label = "Tier 0 (SDXL-Lightning RealVisXL Engine)" if is_sdxl else "Tier 0 (FLUX.1-schnell via Cloudflare Workers AI)"

        # Determine if this is an image modification/refinement request on an active image
        edit_prompt = req.edit_instruction or req.prompt
        if "seamless modification into:" in edit_prompt.lower():
            edit_prompt = edit_prompt.split("seamless modification into:")[-1].strip()

        gateway_result = None

        # 2.0 Dynamic Paid Gateway Execution (runs automatically when Supabase has an API key for fal/openai/google)
        if active_provider_key in ("fal", "openai", "google"):
            try:
                logger.info(f"[AI Gateway] Executing '{active_model_key}' via '{active_provider_key}' for task '{resolved_task}'")
                gateway_result = await self.model_router.execute(
                    model_cfg=resolved_model_cfg,
                    task=resolved_task,
                    prompt=edit_prompt if resolved_task == "image_edit" else effective_prompt,
                    width=req.width or 1024,
                    height=req.height or 1024,
                    aspect_ratio=req.aspect_ratio or "1:1",
                    seed=req.seed or 42,
                    negative_prompt=req.negative_prompt,
                    reference_image_url=ref_url,
                )
                if gateway_result and gateway_result.image_bytes:
                    direct_url = await _store_generated(gateway_result.image_bytes, f"{active_provider_key}_{active_model_key}")
                    if direct_url:
                        tier_label = f"AI Gateway ({resolved_model_cfg.get('display_name', active_model_key)})"
                        logger.info(f"[AI Gateway] '{active_model_key}' succeeded in {gateway_result.latency_ms}ms: {direct_url}")
            except Exception as gw_err:
                logger.warning(f"[AI Gateway] Paid provider '{active_provider_key}' failed ({gw_err}); falling back to local/free ladder.")

        # 2a. Explicit Local Inference Request (only if user explicitly selected local/turbo)
        if requested_model in ("local", "offline", "turbo") and self.local_diffusion and await self.local_diffusion.is_available():
            logger.info(f"[Generation] Routing to Local Apple Silicon Metal GPU service ({requested_model})...")
            try:
                if is_edit_request and ref_url:
                    local_bytes = await self.local_diffusion.edit_image(
                        image_url_or_base64=ref_url,
                        prompt=edit_prompt,
                        seed=req.seed or 42
                    )
                    if local_bytes:
                        direct_url = await _store_generated(local_bytes, "local_edit", allow_local=False)
                        if direct_url:
                            tier_label = "Tier 0 (Local Diffusion on Apple Silicon Metal GPU)"
                            logger.info(f"[Generation] Local Metal edit succeeded: {direct_url}")
                elif not has_face_lock:
                    local_bytes = await self.local_diffusion.generate_image(
                        prompt=effective_prompt,
                        width=req.width or 1024,
                        height=req.height or 1024,
                        seed=req.seed or 42
                    )
                    if local_bytes:
                        direct_url = await _store_generated(local_bytes, "local_gen", allow_local=False)
                        if direct_url:
                            tier_label = "Tier 0 (Local Diffusion on Apple Silicon Metal GPU)"
                            logger.info(f"[Generation] Local Metal generation succeeded: {direct_url}")
            except Exception as e:
                logger.warning(f"[Generation] Local Metal diffusion error: {e}")

        # 2b. Remote Image Editing (FLUX.1 Kontext Pro via Pollinations)
        if not direct_url and is_edit_request and ref_url:
            tier_label = "Tier 1 (FLUX.1 Kontext Pro Image Editing)"
            try:
                logger.info(f"[Image-Edit] Invoking FLUX.1 Kontext Pro for ChatGPT-quality edit: {edit_prompt[:120]}...")
                edit_bytes = await self.diffusion_gateway.edit_image(
                    image_url_or_base64=ref_url,
                    prompt=edit_prompt,
                    seed=req.seed or 42
                )
                if edit_bytes:
                    direct_url = await _store_generated(edit_bytes, "cf_edit", allow_local=False)
                    if direct_url:
                        logger.info(f"[Image-Edit] FLUX.1 Kontext Pro edit successfully uploaded: {direct_url}")
            except Exception as e:
                logger.error(f"[Image-Edit] FLUX.1 Kontext Pro edit encountered error: {e}")


        # 2b. Face-Lock Reference Photo Generation (InstantID via HF)
        if not direct_url and has_face_lock and ref_url and not is_edit_request:
            tier_label = "Tier 1 (InstantID Face-Lock via Hugging Face)"
            try:
                logger.info("[Generation] Invoking Hugging Face InstantID for 100% Face Preservation...")
                instant_bytes = await self.facelock_engine.generate_with_face(
                    face_image_url_or_path=ref_url,
                    prompt=effective_prompt,
                    negative_prompt=req.negative_prompt,
                    seed=req.seed or 42
                )
                if instant_bytes:
                    direct_url = await _store_generated(instant_bytes, "instantid")
                    if direct_url:
                        logger.info(f"[Generation] InstantID successfully uploaded: {direct_url}")
            except Exception as e:
                logger.error(f"[Generation] InstantID generation encountered error: {e}")
        # Optimize prompt for serverless diffusion (strip markdown, clamp <= 1800 chars)
        effective_prompt = self._optimize_prompt_for_diffusion(effective_prompt)

        # 2c. Primary Serverless Engine: Cloudflare Workers AI (Free daily allowance, clean raw bytes)
        if not direct_url and not is_sdxl and self.cloudflare_client and self.cloudflare_client.is_configured:
            try:
                logger.info("[Generation] Invoking Cloudflare Workers AI for serverless generation...")
                cf_bytes = await self.cloudflare_client.generate_image(
                    prompt=effective_prompt,
                    width=req.width or 1024,
                    height=req.height or 1024,
                    seed=req.seed or 42,
                    num_steps=8
                )
                if cf_bytes:
                    direct_url = await _store_generated(cf_bytes, "cf_flux")
                    if direct_url:
                        tier_label = "Tier 0 (FLUX.1-schnell via Cloudflare Workers AI)"
                        logger.info(f"[Generation] Cloudflare Workers AI successfully uploaded: {direct_url}")
            except Exception as e:
                logger.error(f"[Generation] Cloudflare Workers AI encountered error: {e}")

        # 2d. Composite Diffusion Engine (Sidecar on Port 8001 / Local MPS / HF)
        if not direct_url and self.diffusion_engine:
            try:
                logger.info(f"[Generation] Invoking Diffusion Engine for prompt: '{effective_prompt[:60]}...'")
                gen_bytes = await self.diffusion_engine.generate_image(
                    prompt=effective_prompt,
                    width=req.width or 1024,
                    height=req.height or 1024,
                    seed=req.seed or 42,
                    negative_prompt=req.negative_prompt
                )
                if gen_bytes:
                    direct_url = await _store_generated(gen_bytes, "sdxl")
                    if direct_url:
                        tier_label = "Tier 0 (SDXL-Lightning RealVisXL Engine)"
                        logger.info(f"[Generation] SDXL generation uploaded: {direct_url}")
            except Exception as e:
                logger.warning(f"[Generation] Diffusion Engine failed: {e}")

        # 2e. Secondary Fallback: Direct Hugging Face FLUX.1
        if not direct_url and self.cloud_diffusion:
            try:
                logger.info("[Generation] Falling back to Hugging Face FLUX.1-schnell...")
                flux_bytes = await self.cloud_diffusion.generate_flux(
                    prompt=effective_prompt,
                    width=req.width or 1024,
                    height=req.height or 1024,
                    seed=req.seed or 42
                )
                if flux_bytes:
                    direct_url = await _store_generated(flux_bytes, "flux")
                    if direct_url:
                        tier_label = "Tier 0 (FLUX.1-schnell via Hugging Face)"
                        logger.info(f"[Generation] FLUX.1 successfully uploaded: {direct_url}")
            except Exception as e:
                logger.error(f"[Generation] FLUX.1 generation encountered error: {e}")

        # 2f. Reliable Fallback Gateway: Authenticated Pollinations gateway
        if not direct_url:
            tier_label = "Tier 0 (FLUX.1-schnell via Pollinations Gateway)"
            logger.info("[Generation] Fetching image bytes from Pollinations gateway...")
            try:
                poll_bytes = await self.diffusion_gateway.generate_image_bytes(
                    prompt=effective_prompt,
                    width=req.width or 1024,
                    height=req.height or 1024,
                    seed=req.seed or 42,
                    model="flux"
                )
                if poll_bytes:
                    direct_url = await _store_generated(poll_bytes, "cf_flux")
            except Exception as e:
                logger.warning(f"[Generation] Error generating Pollinations image bytes: {e}")

        if not direct_url:
            if user_id and user_id != "00000000-0000-0000-0000-000000000000":
                try:
                    admin = get_supabase_admin()
                    admin.table("ai_usage_logs").insert({
                        "user_id": user_id,
                        "task_id": task_id,
                        "provider_key": active_provider_key,
                        "model_key": active_model_key,
                        "operation": resolved_task,
                        "resolution": f"{req.width or 1024}x{req.height or 1024}",
                        "provider_cost_usd": 0.0,
                        "credits_charged": 0.0,
                        "latency_ms": 0,
                        "is_fallback_used": True,
                        "status": "failed",
                    }).execute()
                except Exception:
                    pass
            raise HTTPException(
                status_code=503,
                detail="Image generation is currently unavailable across all AI providers. Your credits were not charged. Please try again.",
            )

        # Determine visual category using multi-stage classifier
        style_hint = (req.structured_metadata or {}).get("style_preset") or (req.structured_metadata or {}).get("style")
        assigned_category = CategoryClassifier.classify(
            prompt=effective_prompt,
            explicit_style=style_hint,
            explicit_category=req.category
        )

        # ── 3. Record Task in State Store ─────────────────────────────────────
        self.task_store.save_task(task_id, {
            "tier": tier_label,
            "status": "completed",
            "progress": 100,
            "output_url": direct_url,
            "category": assigned_category,
            "prompt": effective_prompt,
            "has_face_lock": has_face_lock,
            "extracted_features": extracted_face_tokens
        })

        # ── 4. Cloud Persistence: Attempt Supabase Jobs Table Insert ──────────
        if user_id and user_id != "00000000-0000-0000-0000-000000000000":
            try:
                admin = get_supabase_admin()
                admin.table("jobs").insert({
                    "id": str(uuid.uuid4()),
                    "job_id": task_id,
                    "user_id": user_id,
                    "remixed_from_prompt_id": req.remixed_from_prompt_id,
                    "type": "IMAGE_GEN",
                    "status": "completed",
                    "category": assigned_category,
                    "prompt_text": effective_prompt,
                    "prompt": effective_prompt,
                    "model_used": "sdxl_lightning" if is_sdxl else "flux",
                    "preview_image_url": direct_url,
                    "preview_url": direct_url,
                    "master_image_url": master_url or direct_url,
                    "tool_applied": "remix" if req.remixed_from_prompt_id else ("face_lock" if has_face_lock else "text_to_image"),
                    "aspect_ratio": f"{req.width}:{req.height}" if req.width and req.height else "1:1",
                    "dimensions": f"{req.width or 1024}x{req.height or 1024}",
                    "seed": req.seed or 42,
                    "credits_deducted": cost,
                    "is_download_unlocked": False,
                    "idempotency_key": req.idempotency_key,
                    "provider_key": active_provider_key,
                    "model_key": active_model_key,
                    "metadata": req.structured_metadata or {}
                }).execute()
                logger.info(f"[Cloud Jobs] Persisted generation {task_id} (category: '{assigned_category}') for user {user_id}")
            except Exception as e:
                logger.debug(f"[Cloud Jobs] Table save skipped or pending migration: {e}")

            try:
                admin = get_supabase_admin()
                safe_uid = None if user_id == "00000000-0000-0000-0000-000000000000" else user_id
                admin.table("ai_usage_logs").insert({
                    "user_id": safe_uid,
                    "task_id": task_id,
                    "provider_key": gateway_result.provider_key if gateway_result else active_provider_key,
                    "model_key": gateway_result.model_key if gateway_result else active_model_key,
                    "operation": resolved_task,
                    "resolution": f"{req.width or 1024}x{req.height or 1024}",
                    "provider_cost_usd": gateway_result.provider_cost_usd if gateway_result else 0.0,
                    "credits_charged": cost,
                    "latency_ms": gateway_result.latency_ms if gateway_result else 0,
                    "is_fallback_used": is_fallback_used or (gateway_result is None and active_provider_key in ("fal", "openai", "google")),
                    "status": "completed" if direct_url else "failed",
                }).execute()
            except Exception as log_err:
                logger.debug(f"[Usage Telemetry] ai_usage_logs insert skipped (pending migration 010): {log_err}")

            # 2-phase credit settlement or 100% auto-refund on failure
            used_free_fallback = gateway_result is None and active_provider_key in ("fal", "openai", "google")
            settled_cost = 0.0 if used_free_fallback else cost
            if hasattr(self.wallet_service, "settle_or_refund"):
                await self.wallet_service.settle_or_refund(
                    user_id=user_id,
                    task_id=task_id,
                    reserved_amount=cost,
                    actual_cost=settled_cost,
                    status="completed" if direct_url else "failed",
                )

        return GenerationDispatchResponse(
            task_id=task_id,
            tier=tier_label,
            status="ready",
            estimated_seconds=18 if has_face_lock else 6,
            direct_image_url=direct_url,
            category=assigned_category
        )

    def get_status(self, task_id: str, user_id: Optional[str] = None) -> GenerationStatusResponse:
        task = self.task_store.get_task(task_id)
        if task and user_id and task.get("user_id") and str(task.get("user_id")) != str(user_id):
            return GenerationStatusResponse(
                task_id=task_id,
                status="not_found",
                progress=0,
                output_url=None,
                category="General",
            )
        if not task:
            try:
                admin = get_supabase_admin()
                query = admin.table("jobs").select("job_id, status, preview_url, preview_image_url, category").eq("job_id", task_id)
                if user_id and user_id not in ("undefined", "null", "guest", "00000000-0000-0000-0000-000000000000"):
                    query = query.eq("user_id", user_id)
                res = query.maybe_single().execute()
                if res and res.data:
                    row = res.data
                    url = row.get("preview_url") or row.get("preview_image_url") or row.get("image_url")
                    db_status = row.get("status") or ("completed" if url else "processing")
                    return GenerationStatusResponse(
                        task_id=task_id,
                        status=db_status,
                        progress=100 if url else 50,
                        output_url=url,
                        category=row.get("category", "General"),
                    )
            except Exception as e:
                logger.debug(f"[Status] DB fallback lookup skipped: {e}")
            return GenerationStatusResponse(
                task_id=task_id,
                status="not_found",
                progress=0,
                output_url=None,
                category="General"
            )
        return GenerationStatusResponse(
            task_id=task_id,
            status=task.get("status", "unknown"),
            progress=task.get("progress", 0),
            output_url=task.get("output_url"),
            category=task.get("category", "General")
        )

    def get_websocket_phases(self, task_id: str) -> List[Dict[str, Any]]:
        task = self.task_store.get_task(task_id) or {}
        has_face_lock = task.get("has_face_lock", False)

        if has_face_lock:
            return [
                {"progress": 20, "status": "scanning_face", "message": "Gemini scanning facial contours..."},
                {"progress": 50, "status": "locking_identity", "message": "InstantID locking identity vectors..."},
                {"progress": 80, "status": "rendering", "message": "Synthesizing styled portrait with preserved identity..."},
                {"progress": 100, "status": "completed", "message": "Identity-locked master rendered!"}
            ]
        else:
            return [
                {"progress": 20, "status": "queued", "message": "Preparing SDXL Lightning diffusion engine..."},
                {"progress": 50, "status": "compiling", "message": "Compiling diffusion prompt tokens..."},
                {"progress": 80, "status": "diffusing", "message": "RealVisXL generating photorealistic latents on Metal MPS..."},
                {"progress": 100, "status": "completed", "message": "High-fidelity visual generation complete!"}
            ]
