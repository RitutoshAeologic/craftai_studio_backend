import asyncio
import base64
import io
import os
import uuid
import httpx
import urllib.parse
import numpy as np
import cv2
from PIL import Image, ImageEnhance, ImageFilter, ImageDraw, ImageOps, ImageFont
import rembg
from typing import Optional, Tuple, List, Dict, Any
from app.infrastructure.clients.base import IDiffusionGateway, IVisionClient
from app.infrastructure.clients.vision_factory import VisionClientFactory
from app.infrastructure.clients.huggingface_client import HuggingFaceClient
from app.infrastructure.clients.onnx_upscaler_client import OnnxUpscalerClient
from app.infrastructure.storage.task_store import ITaskStore
from app.infrastructure.storage.storage_provider import IStorageProvider, StorageFactory
from app.services.moderation_service import ModerationService
from app.infrastructure.tools import (
    IInpaintEngine,
    IColorizeEngine,
    IBackgroundRemoverEngine,
    IUpscalerEngine,
    ToolEngineFactory
)
from app.services.lighting_harmonizer import LightingHarmonizer
from app.services.palette_extractor import PaletteExtractor
from app.services.wallet_service import IWalletService, SupabaseWalletService

from app.schemas.tools import (
    ToolPresetRequest,
    ToolPresetResponse,
    RemoveBackgroundRequest,
    RemoveBackgroundResponse,
    UpscaleRequest,
    UpscaleResponse,
    AiBackgroundRequest,
    AiBackgroundResponse,
    AiExpandRequest,
    AiExpandResponse,
    ProductDetailRequest,
    ProductDetailResponse,
    ProductPackResponse,
    MarketingPosterRequest,
    MarketingPosterResponse,
    RemoveObjectRequest,
    RemoveObjectResponse,
    MagicGrabRequest,
    MagicGrabResponse,
    ColorizeRequest,
    ColorizeResponse,
)
from app.services.lama_inpaint_service import LamaInpaintService
from app.services.ddcolor_service import DDColorService
from app.core.supabase_client import get_supabase_admin
from app.core.exceptions import AppException, ValidationException, InsufficientCreditsException
from app.core.logging import logger

FALLBACK_TOOL_IMAGE = "https://images.unsplash.com/photo-1544005313-94ddf0286df2?auto=format&fit=crop&w=1024&q=80"

BACKDROP_PRESET_URLS = {
    "marble": "https://images.unsplash.com/photo-1590381105924-c72589b9ef3f?auto=format&fit=crop&w=1200&q=80",
    "wood": "https://images.unsplash.com/photo-1546484396-fb3fc6f95f98?auto=format&fit=crop&w=1200&q=80",
    "neon": "https://images.unsplash.com/photo-1550684848-fac1c5b4e853?auto=format&fit=crop&w=1200&q=80",
    "smart": "https://images.unsplash.com/photo-1618221195710-dd6b41faaea6?auto=format&fit=crop&w=1200&q=80",
}

CUSTOM_THEME_URLS = {
    "beach": "https://images.unsplash.com/photo-1507525428034-b723cf961d3e?auto=format&fit=crop&w=1200&q=80",
    "nature": "https://images.unsplash.com/photo-1513836279014-a89f7a76ae86?auto=format&fit=crop&w=1200&q=80",
    "forest": "https://images.unsplash.com/photo-1513836279014-a89f7a76ae86?auto=format&fit=crop&w=1200&q=80",
    "cafe": "https://images.unsplash.com/photo-1501339847302-ac426a4a7cbb?auto=format&fit=crop&w=1200&q=80",
    "coffee": "https://images.unsplash.com/photo-1501339847302-ac426a4a7cbb?auto=format&fit=crop&w=1200&q=80",
    "luxury": "https://images.unsplash.com/photo-1600585154340-be6161a56a0c?auto=format&fit=crop&w=1200&q=80",
    "street": "https://images.unsplash.com/photo-1514565131-fce0801e5785?auto=format&fit=crop&w=1200&q=80",
    "cyber": "https://images.unsplash.com/photo-1515260268569-9271009adfdb?auto=format&fit=crop&w=1200&q=80",
}

_BACKDROP_CACHE = {}


class ToolService:
    def __init__(
        self,
        diffusion_gateway: Optional[IDiffusionGateway] = None,
        task_store: Optional[ITaskStore] = None,
        hf_client: Optional[HuggingFaceClient] = None,
        onnx_client: Optional[OnnxUpscalerClient] = None,
        inpaint_engine: Optional[IInpaintEngine] = None,
        colorize_engine: Optional[IColorizeEngine] = None,
        bg_remover_engine: Optional[IBackgroundRemoverEngine] = None,
        upscaler_engine: Optional[IUpscalerEngine] = None,
        storage_provider: Optional[IStorageProvider] = None,
        vision_client: Optional[IVisionClient] = None,
        wallet_service: Optional[IWalletService] = None,
        **kwargs
    ):
        self.diffusion_gateway = diffusion_gateway
        self.task_store = task_store
        self.hf_client = hf_client
        self.onnx_client = onnx_client
        self.inpaint_engine = inpaint_engine or ToolEngineFactory.get_inpaint_engine()
        self.colorize_engine = colorize_engine or ToolEngineFactory.get_colorize_engine()
        self.bg_remover_engine = bg_remover_engine or ToolEngineFactory.get_bg_remover_engine()
        self.upscaler_engine = upscaler_engine or ToolEngineFactory.get_upscaler_engine()
        self.storage_provider = storage_provider or StorageFactory.get_storage_provider()
        self.vision_client = vision_client or VisionClientFactory.get_vision_client()
        self.wallet_service = wallet_service or SupabaseWalletService()
        self._rembg_session = None

    async def _ensure_and_deduct_tool_credits(
        self,
        user_id: Optional[str],
        cost: float,
        task_id: str,
        reason: str,
    ) -> int:
        """Atomically deducts tool credits via WalletService; skips when cost <= 0."""
        if cost <= 0 or not user_id:
            return 0
        res = await self.wallet_service.deduct_credits(
            user_id=user_id,
            amount=cost,
            task_id=task_id,
            reason=reason,
        )
        if not res.get("success"):
            raise InsufficientCreditsException(
                res.get("error") or f"Insufficient credits. Required: {int(cost)} Cr."
            )
        return int(cost)

    def _get_rembg_session(self):
        if self._rembg_session is None:
            for model_name in ["u2netp", "u2net", "isnet-general-use"]:
                try:
                    self._rembg_session = rembg.new_session(model_name)
                    logger.info(f"[Tool: Background Removal] Loaded {model_name} session")
                    break
                except Exception as e:
                    logger.warning(f"[Tool: Background Removal] Model {model_name} load notice: {e}")
        return self._rembg_session

    @staticmethod
    def _normalize_image_orientation(image_bytes: bytes) -> bytes:
        """
        Normalizes EXIF orientation on input images.
        Smartphone cameras encode orientation in EXIF tags (e.g. tag 0x0112 = 6 for 90 deg CW).
        Physically transposes pixel grid to upright orientation and clears EXIF orientation
        to prevent downstream neural models and Flutter viewers from rendering rotated images.
        """
        try:
            pil_img = Image.open(io.BytesIO(image_bytes))
            exif = pil_img.getexif()
            if exif and 0x0112 in exif and exif[0x0112] != 1:
                transposed = ImageOps.exif_transpose(pil_img)
                buf = io.BytesIO()
                fmt = pil_img.format or ("PNG" if transposed.mode == "RGBA" else "JPEG")
                transposed.save(buf, format=fmt)
                return buf.getvalue()
        except Exception as e:
            logger.debug(f"[Tool: Orientation] Normalization skipped: {e}")
        return image_bytes

    @staticmethod
    def _preserve_object_integrity(cutout_img: Image.Image, orig_img: Image.Image) -> Image.Image:
        """
        Topological flood-fill object hole restoration.
        Background removal models often falsely classify internal regions of an object
        (e.g. white sneaker soles, laces, shirt patterns, glass, jewelry, reflections)
        as background because their color matches the backdrop.
        This algorithm identifies all enclosed interior holes within the object silhouette
        and restores their original RGB pixels with solid alpha (255), guaranteeing
        that NO part of the object is ever erased or eaten away.
        """
        try:
            cutout_rgba = np.array(cutout_img.convert("RGBA"))
            orig_rgb = np.array(orig_img.convert("RGB"))

            # Ensure spatial dimensions match
            if cutout_rgba.shape[:2] != orig_rgb.shape[:2]:
                orig_rgb = cv2.resize(orig_rgb, (cutout_rgba.shape[1], cutout_rgba.shape[0]), interpolation=cv2.INTER_LANCZOS4)

            alpha = cutout_rgba[:, :, 3]
            h, w = alpha.shape

            # 1. Binarize alpha to find outer object boundary
            binary_fg = (alpha > 30).astype(np.uint8) * 255

            # 2. Pad by 2 pixels to allow floodfill around boundaries
            padded = np.pad(binary_fg, 2, mode="constant", constant_values=0)
            inv = cv2.bitwise_not(padded)

            ff_mask = np.zeros((h + 6, w + 6), dtype=np.uint8)
            filled = inv.copy()
            cv2.floodFill(filled, ff_mask, (0, 0), 0)

            # 'filled' now contains 255 ONLY at enclosed internal holes
            internal_holes = filled[2:-2, 2:-2]

            # 3. For any enclosed hole, restore original RGB pixels and set alpha to 255
            hole_mask = (internal_holes > 128) & (alpha < 200)
            if np.any(hole_mask):
                cutout_rgba[hole_mask, :3] = orig_rgb[hole_mask]
                cutout_rgba[hole_mask, 3] = 255
                logger.info(f"[Tool: Background Removal] Restored {int(np.sum(hole_mask))} internal object pixels")

            return Image.fromarray(cutout_rgba, mode="RGBA")
        except Exception as e:
            logger.warning(f"[Tool: Background Removal] Object integrity preservation skipped: {e}")
            return cutout_img

    @staticmethod
    def _get_font(size: int) -> ImageFont.ImageFont:
        for font_name in [
            "Helvetica.ttc",
            "Arial.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "/Library/Fonts/Arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "DejaVuSans.ttf",
        ]:
            try:
                return ImageFont.truetype(font_name, size)
            except Exception:
                pass
        try:
            return ImageFont.load_default(size=size)
        except Exception:
            return ImageFont.load_default()

    async def _resolve_job_image_url(self, image_id: Optional[str], user_id: Optional[str] = None) -> Optional[str]:
        if not image_id:
            return None
        try:
            admin = get_supabase_admin()
            query = admin.table("jobs").select("preview_url, preview_image_url").or_(f"id.eq.{image_id},job_id.eq.{image_id}")
            if user_id and user_id != "00000000-0000-0000-0000-000000000000":
                query = query.eq("user_id", user_id)
            res = query.execute()
            if res.data and len(res.data) > 0:
                row = res.data[0]
                return row.get("preview_url") or row.get("preview_image_url")
        except Exception as e:
            logger.warning(f"[Tool: Storage] Could not resolve job image URL for '{image_id}': {e}")
        return None

    async def _download_image_bytes(self, url: Optional[str]) -> bytes:
        if not url:
            raise ValidationException("Image URL or image data is required.")
        if url.startswith("data:"):
            _, encoded = url.split(",", 1)
            raw = base64.b64decode(encoded)
            return self._normalize_image_orientation(raw)
        if not url.startswith("http://") and not url.startswith("https://"):
            try:
                raw = base64.b64decode(url)
                return self._normalize_image_orientation(raw)
            except Exception:
                pass
        # SSRF Guard: validate scheme, block loopback/private/link-local/metadata IPs & DNS targets
        from urllib.parse import urlparse
        import ipaddress
        import socket
        parsed = urlparse(url)
        host = (parsed.hostname or "").strip().lower()
        if parsed.scheme not in ("http", "https") or not host:
            raise ValidationException("Invalid external image URL.")
        if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or host.endswith(".local") or host.endswith(".internal"):
            raise ValidationException("Blocked internal image URL.")
        try:
            infos = socket.getaddrinfo(host, None)
            for info in infos:
                ip_obj = ipaddress.ip_address(info[4][0])
                if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
                    raise ValidationException("Blocked private or internal network image URL.")
        except ValidationException:
            raise
        except Exception:
            raise ValidationException("Could not resolve external image host.")

        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"
        }
        try:
            async with httpx.AsyncClient(timeout=15.0, headers=headers, follow_redirects=False) as client:
                resp = await client.get(url)
                if resp.status_code == 200:
                    return self._normalize_image_orientation(resp.content)
                logger.warning(f"[Tool: Image Fetch] HTTP {resp.status_code} for {url[:60]}")
        except Exception as dl_err:
            logger.warning(f"[Tool: Image Fetch] Download notice: {dl_err}. Trying fallback.")
        
        raise ValidationException(f"Failed to fetch image from {url[:80]}. Please verify the image file or URL.")

    async def _upload_to_supabase(self, image_bytes: bytes, folder: str = "tool_edits", ext: str = "png") -> Optional[str]:
        """Delegates upload to active IStorageProvider."""
        content_type = "image/png" if ext == "png" else "image/jpeg"
        return await self.storage_provider.upload(image_bytes, folder=folder, file_prefix=folder, ext=ext, content_type=content_type)

    def _process_image_cpu(self, input_bytes: bytes, action: str, preset: str, lock_subject: bool) -> bytes:
        img = Image.open(io.BytesIO(input_bytes)).convert("RGB")
        w, h = img.size
        action_lower = (action or "").lower()
        preset_lower = (preset or "").lower()

        if "relight" in action_lower or "lighting" in action_lower:
            arr = np.array(img, dtype=np.float32)
            if "golden" in preset_lower or "hour" in preset_lower:
                arr[:, :, 0] = np.clip(arr[:, :, 0] * 1.22, 0, 255)
                arr[:, :, 1] = np.clip(arr[:, :, 1] * 1.08, 0, 255)
                arr[:, :, 2] = np.clip(arr[:, :, 2] * 0.82, 0, 255)
                img = Image.fromarray(arr.astype(np.uint8))
                img = ImageEnhance.Color(img).enhance(1.2)
                img = ImageEnhance.Contrast(img).enhance(1.1)
            elif "neon" in preset_lower or "studio_neon" in preset_lower:
                arr[:, :, 0] = np.clip(arr[:, :, 0] * 1.15, 0, 255)
                arr[:, :, 2] = np.clip(arr[:, :, 2] * 1.25, 0, 255)
                img = Image.fromarray(arr.astype(np.uint8))
                img = ImageEnhance.Contrast(img).enhance(1.3)
                img = ImageEnhance.Color(img).enhance(1.35)
            elif "rim" in preset_lower:
                enhancer = ImageEnhance.Contrast(img)
                img = enhancer.enhance(1.3)
                enhancer = ImageEnhance.Brightness(img)
                img = enhancer.enhance(1.05)
            else:
                img = ImageEnhance.Contrast(img).enhance(1.15)
                img = ImageEnhance.Brightness(img).enhance(1.08)

        elif "bokeh" in action_lower:
            blurred_bg = img.filter(ImageFilter.GaussianBlur(radius=18))
            Y, X = np.ogrid[:h, :w]
            center_x, center_y = w / 2, h / 2
            dist = np.sqrt(((X - center_x) / (w * 0.42)) ** 2 + ((Y - center_y) / (h * 0.48)) ** 2)
            mask_arr = np.clip((dist - 0.5) / 0.5, 0, 1)
            mask = Image.fromarray((mask_arr * 255).astype(np.uint8)).convert("L")
            img = Image.composite(blurred_bg, img, mask)

        elif "upscale" in action_lower:
            new_w, new_h = min(w * 2, 4096), min(h * 2, 4096)
            img = img.resize((new_w, new_h), resample=Image.Resampling.LANCZOS)
            img = img.filter(ImageFilter.UnsharpMask(radius=2, percent=140, threshold=3))

        output_io = io.BytesIO()
        img.save(output_io, format="PNG", optimize=True)
        return output_io.getvalue()

    async def execute_preset_tool(self, req: ToolPresetRequest) -> ToolPresetResponse:
        safe_id = (req.image_id or "job")[:8]
        task_id = f"tool_{safe_id}_{uuid.uuid4().hex[:6]}"
        effective_url = req.image_url

        try:
            if not effective_url and req.image_id:
                resolved = await self._resolve_job_image_url(req.image_id, getattr(req, "user_id", None))
                if resolved:
                    effective_url = resolved

            if not effective_url and not getattr(req, "image_base64", None):
                raise ValidationException("Please provide a valid image to upscale.")

            input_bytes = await self._download_image_bytes(effective_url)
            output_bytes = await asyncio.to_thread(
                self._process_image_cpu,
                input_bytes,
                req.action,
                req.target_preset,
                req.lock_subject
            )

            output_url = await self._upload_to_supabase(output_bytes, folder="tool_edits", ext="png")
            if not output_url:
                b64_str = base64.b64encode(output_bytes).decode("utf-8")
                output_url = f"data:image/png;base64,{b64_str}"

            if self.task_store:
                self.task_store.save_task(task_id, {
                    "status": "completed",
                    "progress": 100,
                    "output_url": output_url,
                    "applied_tool": req.action,
                    "target_preset": req.target_preset,
                    "tier": "Zero-Token CPU Optical Tool"
                })

            return ToolPresetResponse(
                task_id=task_id,
                status="completed",
                applied_tool=req.action,
                subject_masked=req.lock_subject,
                tokens_consumed=0,
                output_url=output_url,
                image_url=output_url
            )
        except AppException:
            raise
        except Exception as e:
            logger.error(f"[Tool: Preset Transform] Failed: {e}", exc_info=True)
            raise ValidationException(f"Failed to apply preset transform: {str(e)}")

    @staticmethod
    def _validate_image_has_subject(orig_pil: Image.Image, error_subject: str = "foreground subject") -> None:
        orig_gray = np.array(orig_pil.convert("L"))
        if np.std(orig_gray) < 8.0:
            raise ValidationException(
                "We couldn't find a clear main subject in this photo. Please upload a photo of a person, product, or object."
            )

    @staticmethod
    def _validate_subject(orig_pil: Image.Image, cutout_bytes: bytes, error_subject: str = "foreground subject") -> None:
        ToolService._validate_image_has_subject(orig_pil, error_subject)

        cutout_pil = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
        cutout_rgba = np.array(cutout_pil)
        alpha = cutout_rgba[:, :, 3]
        total = float(alpha.size)
        fg_confident = np.sum(alpha > 180) / total if total > 0 else 0.0
        if fg_confident < 0.025:
            raise ValidationException(
                "We couldn't detect a single main subject to separate from the background. Please try a photo with a clearer person, product, or object."
            )

    async def remove_background(self, req: RemoveBackgroundRequest) -> RemoveBackgroundResponse:
        task_id = f"tool_rmbg_{uuid.uuid4().hex[:8]}"
        target_url = req.image_url or req.imageUrl
        if not target_url and not getattr(req, "image_base64", None):
            raise ValidationException("Please upload or provide an image to remove the background.")
        try:
            logger.info(f"[Tool: Background Removal] Processing: {(target_url or 'base64')[:80]}...")
            if getattr(req, 'image_base64', None):
                b64 = req.image_base64.split(",", 1)[-1] if "," in req.image_base64 else req.image_base64
                input_bytes = self._normalize_image_orientation(base64.b64decode(b64))
            else:
                input_bytes = await self._download_image_bytes(target_url)

            output_bytes = await self.bg_remover_engine.remove_background(input_bytes)

            output_url = await self._upload_to_supabase(output_bytes, folder="transparent_cutouts", ext="png")
            if not output_url:
                b64_str = base64.b64encode(output_bytes).decode("utf-8")
                output_url = f"data:image/png;base64,{b64_str}"

            if self.task_store:
                self.task_store.save_task(task_id, {
                    "status": "completed",
                    "progress": 100,
                    "output_url": output_url,
                    "tier": "Zero-Token CPU Tool"
                })

            return RemoveBackgroundResponse(
                task_id=task_id,
                status="completed",
                output_url=output_url,
                cutout_url=output_url,
                image_url=output_url,
                url=output_url,
                tokens_consumed=0,
                credits_deducted=0
            )
        except AppException:
            raise
        except Exception as e:
            logger.error(f"[Tool: Background Removal] Error: {e}", exc_info=True)
            raise ValidationException(f"Failed to remove background: {str(e)}")

    def _upscale_image_cpu(self, input_bytes: bytes, scale: int, mode: str) -> tuple:
        input_bytes = self._normalize_image_orientation(input_bytes)
        img = Image.open(io.BytesIO(input_bytes)).convert("RGB")
        orig_w, orig_h = img.size
        original_res = f"{orig_w}x{orig_h}"

        scale = 4 if scale == 4 else 2
        mode_lower = (mode or "photo").lower()

        eff_scale = min(float(scale), 4096.0 / float(max(orig_w, orig_h)))
        target_w = max(1, round(orig_w * eff_scale))
        target_h = max(1, round(orig_h * eff_scale))

        img = img.resize((target_w, target_h), resample=Image.Resampling.LANCZOS)

        if mode_lower == "portrait":
            img = img.filter(ImageFilter.UnsharpMask(radius=1.5, percent=125, threshold=2))
            img = ImageEnhance.Color(img).enhance(1.04)
            img = ImageEnhance.Brightness(img).enhance(1.02)
        elif mode_lower == "anime":
            img = img.filter(ImageFilter.EDGE_ENHANCE_MORE)
            img = img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=130, threshold=1))
            img = ImageEnhance.Color(img).enhance(1.10)
        elif mode_lower == "fast":
            img = img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=100, threshold=3))
        else:
            img = img.filter(ImageFilter.UnsharpMask(radius=2.0, percent=150, threshold=3))
            img = ImageEnhance.Contrast(img).enhance(1.05)

        upscaled_w, upscaled_h = img.size
        upscaled_res = f"{upscaled_w}x{upscaled_h}"

        output_io = io.BytesIO()
        img.save(output_io, format="JPEG", quality=95, optimize=True)
        return output_io.getvalue(), original_res, upscaled_res

    async def upscale_image(self, req: UpscaleRequest) -> UpscaleResponse:
        task_id = f"tool_upscale_{uuid.uuid4().hex[:6]}"
        effective_scale = req.scale_factor if req.scale_factor in (2, 4) else (req.scale if req.scale in (2, 4) else 2)
        effective_mode = (req.mode or "photo").lower()
        effective_url = req.image_url or req.imageUrl

        try:
            if not effective_url and req.image_id:
                resolved = await self._resolve_job_image_url(req.image_id, getattr(req, "user_id", None))
                if resolved:
                    effective_url = resolved

            if not effective_url and not getattr(req, "image_base64", None):
                raise ValidationException("Please provide a valid image to upscale.")
            input_bytes = await self._download_image_bytes(effective_url)
            output_bytes, orig_res, upscaled_res = await self.upscaler_engine.upscale(
                input_bytes,
                effective_scale,
                effective_mode
            )

            # Upload to Supabase Storage with correct file_path definition
            output_url = await self._upload_to_supabase(output_bytes, folder="upscaled_4k", ext="jpg")
            if not output_url:
                b64_str = base64.b64encode(output_bytes).decode("utf-8")
                output_url = f"data:image/jpeg;base64,{b64_str}"

            if self.task_store:
                self.task_store.save_task(task_id, {
                    "status": "completed",
                    "progress": 100,
                    "output_url": output_url,
                    "scale": effective_scale,
                    "mode": effective_mode,
                    "original_resolution": orig_res,
                    "upscaled_resolution": upscaled_res,
                    "tier": "Zero-Token Super-Resolution Tool"
                })

            charged = await self._ensure_and_deduct_tool_credits(
                req.user_id, 2.0, task_id, "tool_upscale"
            )
            engine_label = f"Optical {effective_mode.capitalize()} Super-Resolution (CPU)"
            return UpscaleResponse(
                task_id=task_id,
                status="completed",
                scale=effective_scale,
                mode=effective_mode,
                original_resolution=orig_res,
                upscaled_resolution=upscaled_res,
                output_url=output_url,
                image_url=output_url,
                url=output_url,
                tokens_consumed=charged,
                credits_deducted=charged,
                is_free=charged == 0,
                engine=engine_label
            )
        except AppException:
            raise
        except Exception as e:
            logger.error(f"[Tool: Upscale] Failed: {e}", exc_info=True)
            raise ValidationException(f"Failed to upscale image: {str(e)}")



    def _get_backdrop_image(self, mode: str, custom_backdrop: Optional[str] = None) -> Optional[Image.Image]:
        """Resolves authentic photographic backdrop image with in-memory caching."""
        combo = f"{(mode or '').lower()} {(custom_backdrop or '').lower()}".strip()
        target_url = None
        
        for k, u in CUSTOM_THEME_URLS.items():
            if k in combo:
                target_url = u
                break
                
        if not target_url:
            for k in ("marble", "wood", "neon", "smart"):
                if k in combo:
                    target_url = BACKDROP_PRESET_URLS[k]
                    break
                    
        if not target_url and custom_backdrop and custom_backdrop.strip():
            # Generative diffusion backdrop synthesis for custom prompt
            encoded_prompt = urllib.parse.quote(f"{custom_backdrop.strip()}, cinematic commercial photography, depth of field, 8k resolution")
            target_url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=1200&height=1200&nologo=true&seed=42"

        if not target_url:
            target_url = BACKDROP_PRESET_URLS["smart"]
            
        if target_url in _BACKDROP_CACHE:
            try:
                return Image.open(io.BytesIO(_BACKDROP_CACHE[target_url])).convert("RGBA")
            except Exception:
                pass
                
        try:
            headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
            with httpx.Client(timeout=8.0, follow_redirects=True) as c:
                resp = c.get(target_url, headers=headers)
                if resp.status_code == 200:
                    _BACKDROP_CACHE[target_url] = resp.content
                    return Image.open(io.BytesIO(resp.content)).convert("RGBA")
        except Exception as e:
            logger.warning(f"[Tool: AI Background] Failed to fetch photographic backdrop {target_url}: {e}")
            
        return None

    def _composite_ai_background(self, cutout_bytes: bytes, mode: str, custom_backdrop: Optional[str], harmonize_lighting: bool = True) -> bytes:
        cutout = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
        w, h = cutout.size

        mode_str = (mode or "").lower()
        backdrop_str = (custom_backdrop or "").lower()
        combo = f"{mode_str} {backdrop_str}".strip()

        # Calculate exact contact point using alpha bounding box
        alpha = cutout.split()[-1]
        bbox = alpha.getbbox()
        if bbox:
            min_x, min_y, max_x, max_y = bbox
            base_y = max_y
            cw = max(max_x - min_x, int(w * 0.1))
            center_x = (min_x + max_x) // 2
        else:
            base_y = int(h * 0.88)
            cw = int(w * 0.6)
            center_x = w // 2

        # 1. Pure White Commercial E-Commerce Studio
        if "pure_white" in combo or (mode_str == "pure_white" and not custom_backdrop):
            bg = Image.new("RGBA", (w, h), (255, 255, 255, 255))
            # Soft ambient drop shadow anchored to object bottom
            shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(shadow)
            draw.ellipse([
                center_x - int(cw * 0.55),
                base_y - int(h * 0.025),
                center_x + int(cw * 0.55),
                base_y + int(h * 0.035)
            ], fill=(0, 0, 0, 55))
            shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(6, int(min(w, h) * 0.03))))
            
            # Sharp contact occlusion shadow under object base
            occlusion = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            o_draw = ImageDraw.Draw(occlusion)
            o_draw.ellipse([
                center_x - int(cw * 0.38),
                base_y - int(h * 0.008),
                center_x + int(cw * 0.38),
                base_y + int(h * 0.012)
            ], fill=(0, 0, 0, 140))
            occlusion = occlusion.filter(ImageFilter.GaussianBlur(radius=4))

            bg = Image.alpha_composite(bg, shadow)
            bg = Image.alpha_composite(bg, occlusion)
            bg = Image.alpha_composite(bg, cutout)
            out_io = io.BytesIO()
            bg.convert("RGB").save(out_io, format="PNG", optimize=True)
            return out_io.getvalue()

        # 2. Photorealistic Studio Backdrops (Marble, Wood, Neon, Smart, Custom)
        bg_photo = self._get_backdrop_image(mode_str, custom_backdrop)
        if bg_photo:
            bg_w, bg_h = bg_photo.size
            scale = max(w / bg_w, h / bg_h)
            new_w, new_h = int(bg_w * scale), int(bg_h * scale)
            bg_resized = bg_photo.resize((new_w, new_h), Image.Resampling.LANCZOS)
            left = (new_w - w) // 2
            top = (new_h - h) // 2
            bg_cropped = bg_resized.crop((left, top, left + w, top + h))
            # Gentle depth-of-field blur so product pops with DSLR portrait bokeh
            bg_composite = bg_cropped.filter(ImageFilter.GaussianBlur(radius=2.5))

            # Soft diffuse ambient ground shadow
            shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            s_draw = ImageDraw.Draw(shadow)
            s_draw.ellipse([
                center_x - int(cw * 0.55),
                base_y - int(h * 0.02),
                center_x + int(cw * 0.55),
                base_y + int(h * 0.04)
            ], fill=(0, 0, 0, 110))
            shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(4, int(min(w, h) * 0.025))))

            # Sharp dark contact occlusion shadow
            occlusion = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            o_draw = ImageDraw.Draw(occlusion)
            o_draw.ellipse([
                center_x - int(cw * 0.4),
                base_y - int(h * 0.008),
                center_x + int(cw * 0.4),
                base_y + int(h * 0.012)
            ], fill=(0, 0, 0, 175))
            occlusion = occlusion.filter(ImageFilter.GaussianBlur(radius=3))

            if harmonize_lighting:
                cutout_harmonized = LightingHarmonizer.harmonize(cutout, bg_composite, blend_intensity=0.08)
            else:
                cutout_harmonized = cutout

            bg_composite.paste(shadow, (0, 0), shadow)
            bg_composite.paste(occlusion, (0, 0), occlusion)
            bg_composite.paste(cutout_harmonized, (0, 0), cutout_harmonized)

            out_io = io.BytesIO()
            bg_composite.convert("RGB").save(out_io, format="PNG", optimize=True)
            return out_io.getvalue()

        # 3. Procedural Studio Fallback (if network unavailable)
        bg = Image.new("RGBA", (w, h), (32, 34, 40, 255))
        light = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        l_draw = ImageDraw.Draw(light)
        l_draw.ellipse([int(w * 0.15), int(h * 0.05), int(w * 0.85), int(h * 0.75)], fill=(255, 255, 255, 40))
        light = light.filter(ImageFilter.GaussianBlur(radius=int(min(w, h) * 0.16)))
        bg = Image.alpha_composite(bg, light)
        
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        s_draw = ImageDraw.Draw(shadow)
        s_draw.ellipse([
            center_x - int(cw * 0.55),
            base_y - int(h * 0.025),
            center_x + int(cw * 0.55),
            base_y + int(h * 0.035)
        ], fill=(0, 0, 0, 110))
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=16))
        bg = Image.alpha_composite(bg, shadow)
        bg = Image.alpha_composite(bg, cutout)

        out_io = io.BytesIO()
        bg.convert("RGB").save(out_io, format="PNG", optimize=True)
        return out_io.getvalue()

    async def _try_ai_image_edit(
        self,
        input_bytes: bytes,
        source_url: Optional[str],
        instruction: str,
        *,
        mode: str = "edit_image",
    ) -> Optional[bytes]:
        """
        Hybrid AI image-edit helper.
        Checks active server keys (Gemini, OpenAI, OpenRouter, Pollinations) at runtime
        and applies instruction-based editing without requiring a mobile rebuild.
        Returns None when no paid image-edit key is configured.
        """
        clean_instruction = (instruction or "").strip()
        if not clean_instruction:
            return None

        if mode == "edit_image":
            prompt = (
                "Edit this image according to the instruction while preserving the rest of "
                f"the scene, composition, lighting, and perspective: {clean_instruction}"
            )
        else:
            prompt = (
                "Replace or transform ONLY the background/wall area as requested while keeping "
                f"the foreground subject and room structure natural: {clean_instruction}"
            )

        ref_url = source_url if (source_url and source_url.startswith("http")) else None
        temp_ref_url: Optional[str] = None
        if not ref_url:
            temp_ref_url = await self._upload_to_supabase(input_bytes, folder="ai_edit_inputs", ext="png")
            ref_url = temp_ref_url

        try:
            # 1. Google Gemini / OpenAI via ModelRouter (reads .env + Supabase ai_provider_secrets)
            try:
                from app.services.config_service import ConfigService
                from app.infrastructure.clients.provider_registry import ModelRouter

                router = ModelRouter()
                for model_key in ("gemini_flash_image", "gpt_image_1"):
                    cfg, _ = router.resolve_model(model_key, task="image_edit")
                    pk = (cfg.get("provider_key") or "").lower()
                    if pk not in ("google", "openai") or not ConfigService.is_provider_configured(pk):
                        continue
                    if not ref_url:
                        continue
                    res = await router.execute(
                        model_cfg=cfg,
                        task="image_edit",
                        prompt=prompt,
                        width=1024,
                        height=1024,
                        aspect_ratio="1:1",
                        seed=42,
                        reference_image_url=ref_url,
                    )
                    if res and res.image_bytes and len(res.image_bytes) > 1000:
                        logger.info(f"[Tool: Hybrid Edit] Succeeded via {pk} ({cfg.get('model_key')})")
                        return res.image_bytes
            except Exception as e:
                logger.warning(f"[Tool: Hybrid Edit] ModelRouter edit skipped/failed: {e}")

            # 2. OpenRouter Multimodal Image Edit (when OPENROUTER_API_KEY is configured)
            try:
                from app.services.config_service import ConfigService
                or_key = ConfigService.get_provider_key("openrouter")
                if or_key:
                    b64_src = base64.b64encode(input_bytes).decode("utf-8")
                    payload = {
                        "model": "google/gemini-2.5-flash-image",
                        "modalities": ["image", "text"],
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_src}"}},
                                    {"type": "text", "text": prompt},
                                ],
                            }
                        ],
                    }
                    headers = {
                        "Authorization": f"Bearer {or_key}",
                        "Content-Type": "application/json",
                    }
                    async with httpx.AsyncClient(timeout=90.0) as client:
                        resp = await client.post("https://openrouter.ai/api/v1/chat/completions", json=payload, headers=headers)
                        if resp.status_code == 200:
                            msg = (resp.json().get("choices") or [{}])[0].get("message", {})
                            images = msg.get("images") or []
                            for img_item in images:
                                img_url = (img_item.get("image_url") or {}).get("url", "")
                                if img_url.startswith("data:image") and "," in img_url:
                                    return base64.b64decode(img_url.split(",", 1)[1])
                                if img_url.startswith("http"):
                                    dl = await client.get(img_url)
                                    if dl.status_code == 200 and len(dl.content) > 1000:
                                        return dl.content
                        else:
                            logger.warning(f"[Tool: Hybrid Edit] OpenRouter HTTP {resp.status_code}: {resp.text[:200]}")
            except Exception as e:
                logger.warning(f"[Tool: Hybrid Edit] OpenRouter edit skipped/failed: {e}")

            # 3. Pollinations Kontext Pro (only if POLLINATIONS_API_KEY is configured)
            try:
                if getattr(settings, "POLLINATIONS_API_KEY", None) and self.diffusion_gateway:
                    src_for_poll = ref_url or f"data:image/png;base64,{base64.b64encode(input_bytes).decode('utf-8')}"
                    poll_bytes = await self.diffusion_gateway.edit_image(
                        image_url_or_base64=src_for_poll,
                        prompt=prompt,
                        seed=42,
                        model="black-forest-labs/flux.1-kontext-pro",
                    )
                    if poll_bytes and len(poll_bytes) > 1000:
                        logger.info("[Tool: Hybrid Edit] Succeeded via Pollinations Kontext Pro")
                        return poll_bytes
            except Exception as e:
                logger.warning(f"[Tool: Hybrid Edit] Pollinations edit skipped/failed: {e}")

            return None
        finally:
            if temp_ref_url:
                try:
                    from app.services.privacy_service import PrivacyService
                    asyncio.create_task(PrivacyService.purge_reference_images([temp_ref_url], delay_seconds=10))
                except Exception:
                    pass

    async def execute_ai_background(self, req: AiBackgroundRequest) -> AiBackgroundResponse:
        ModerationService.assert_all_safe([
            ("ai_background backdrop", getattr(req, "custom_backdrop", None)),
            ("ai_background mode", getattr(req, "mode", None)),
        ])
        task_id = f"tool_bg_{uuid.uuid4().hex[:8]}"
        target_url = req.image_url or req.imageUrl
        if not target_url and not getattr(req, "image_base64", None):
            raise ValidationException("Please upload or provide an image to generate an AI background.")
        try:
            logger.info(f"[Tool: AI Background] Mode: {req.mode} | Processing: {(target_url or 'base64')[:80]}...")
            if getattr(req, 'image_base64', None):
                b64 = req.image_base64.split(",", 1)[-1] if "," in req.image_base64 else req.image_base64
                input_bytes = base64.b64decode(b64)
            else:
                input_bytes = await self._download_image_bytes(target_url)

            # Ensure orientation is upright
            input_bytes = self._normalize_image_orientation(input_bytes)
            orig_pil = Image.open(io.BytesIO(input_bytes)).convert("RGB")
            req_mode = (req.mode or "pure_white").strip().lower()
            custom_instruction = (req.custom_backdrop or "").strip()

            # Hybrid Auto-Upgrade: Instruction-based Edit Image (never run rembg cutout on full-scene edits)
            if req_mode == "edit_image":
                if not custom_instruction:
                    raise ValidationException("Please enter an instruction describing what to edit.")
                charged = await self._ensure_and_deduct_tool_credits(
                    req.user_id, 2.0, task_id, "tool_image_edit"
                )
                try:
                    edited_bytes = await self._try_ai_image_edit(
                        input_bytes,
                        target_url,
                        custom_instruction,
                        mode="edit_image",
                    )
                    if not edited_bytes:
                        raise ValidationException(
                            "Smart Image Edit is temporarily unavailable right now. Please try again shortly."
                        )
                except Exception:
                    if charged > 0 and req.user_id:
                        await self.wallet_service.refund_credits(
                            user_id=req.user_id,
                            amount=float(charged),
                            task_id=task_id,
                            reason="tool_image_edit_refund",
                        )
                    raise
                output_url = await self._upload_to_supabase(edited_bytes, folder="ai_edits", ext="png")
                if not output_url:
                    b64_str = base64.b64encode(edited_bytes).decode("utf-8")
                    output_url = f"data:image/png;base64,{b64_str}"
                return AiBackgroundResponse(
                    task_id=task_id,
                    status="completed",
                    output_url=output_url,
                    image_url=output_url,
                    url=output_url,
                    mode="edit_image",
                    tokens_consumed=charged,
                    credits_deducted=charged,
                    is_free=charged == 0,
                )

            try:
                self._validate_image_has_subject(orig_pil, "foreground subject")
            except ValidationException:
                if custom_instruction:
                    edited_bytes = await self._try_ai_image_edit(
                        input_bytes,
                        target_url,
                        custom_instruction,
                        mode=req_mode,
                    )
                    if edited_bytes:
                        output_url = await self._upload_to_supabase(edited_bytes, folder="ai_backgrounds", ext="png")
                        if not output_url:
                            b64_str = base64.b64encode(edited_bytes).decode("utf-8")
                            output_url = f"data:image/png;base64,{b64_str}"
                        bg_cost = 10.0
                        charged = await self._ensure_and_deduct_tool_credits(
                            req.user_id, bg_cost, task_id, "tool_ai_background"
                        )
                        return AiBackgroundResponse(
                            task_id=task_id,
                            status="completed",
                            output_url=output_url,
                            image_url=output_url,
                            url=output_url,
                            mode=req.mode or "custom_scene",
                            tokens_consumed=charged,
                            credits_deducted=charged,
                            is_free=charged == 0,
                        )
                raise

            # Smart multi-scale inference for CPU performance
            orig_w, orig_h = orig_pil.size
            if max(orig_w, orig_h) > 1024:
                scale = 1024.0 / float(max(orig_w, orig_h))
                infer_w = max(64, int(orig_w * scale))
                infer_h = max(64, int(orig_h * scale))
                infer_pil = orig_pil.resize((infer_w, infer_h), Image.Resampling.BILINEAR)
                infer_buf = io.BytesIO()
                infer_pil.save(infer_buf, format="PNG")
                infer_bytes = infer_buf.getvalue()
                is_downscaled = True
            else:
                infer_bytes = input_bytes
                is_downscaled = False

            # 1. Background removal cutout
            session = self._get_rembg_session()
            if session:
                cutout_bytes = await asyncio.to_thread(rembg.remove, infer_bytes, session=session)
            else:
                cutout_bytes = await asyncio.to_thread(rembg.remove, infer_bytes)

            if is_downscaled:
                cutout_pil = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
                alpha_mask = cutout_pil.split()[3].resize((orig_w, orig_h), Image.Resampling.BILINEAR)
                full_rgba = orig_pil.convert("RGBA")
                full_rgba.putalpha(alpha_mask)
                buf = io.BytesIO()
                full_rgba.save(buf, format="PNG")
                cutout_bytes = buf.getvalue()

            # Subject detection guard on cutout (auto-upgrade room/full-scene custom requests to AI edit if key active)
            try:
                self._validate_subject(orig_pil, cutout_bytes, "foreground subject")
            except ValidationException:
                if custom_instruction:
                    edited_bytes = await self._try_ai_image_edit(
                        input_bytes,
                        target_url,
                        custom_instruction,
                        mode=req_mode,
                    )
                    if edited_bytes:
                        output_url = await self._upload_to_supabase(edited_bytes, folder="ai_backgrounds", ext="png")
                        if not output_url:
                            b64_str = base64.b64encode(edited_bytes).decode("utf-8")
                            output_url = f"data:image/png;base64,{b64_str}"
                        bg_cost = 10.0
                        charged = await self._ensure_and_deduct_tool_credits(
                            req.user_id, bg_cost, task_id, "tool_ai_background"
                        )
                        return AiBackgroundResponse(
                            task_id=task_id,
                            status="completed",
                            output_url=output_url,
                            image_url=output_url,
                            url=output_url,
                            mode=req.mode or "custom_scene",
                            tokens_consumed=charged,
                            credits_deducted=charged,
                            is_free=charged == 0,
                        )
                raise

            # 1b. Restore any internal holes so NO part of the object is removed
            cutout_pil = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
            restored_cutout = self._preserve_object_integrity(cutout_pil, orig_pil)
            buf = io.BytesIO()
            restored_cutout.save(buf, format="PNG")
            cutout_bytes = buf.getvalue()

            # 2. Composite on new backdrop
            output_bytes = await asyncio.to_thread(
                self._composite_ai_background,
                cutout_bytes,
                req.mode or "pure_white",
                req.custom_backdrop,
                getattr(req, "harmonize_lighting", True)
            )

            output_url = await self._upload_to_supabase(output_bytes, folder="ai_backgrounds", ext="png")
            if not output_url:
                b64_str = base64.b64encode(output_bytes).decode("utf-8")
                output_url = f"data:image/png;base64,{b64_str}"

            bg_cost = 0.0 if (req.mode or "pure_white") == "pure_white" else 10.0
            charged = await self._ensure_and_deduct_tool_credits(
                req.user_id, bg_cost, task_id, "tool_ai_background"
            )
            return AiBackgroundResponse(
                task_id=task_id,
                status="completed",
                output_url=output_url,
                image_url=output_url,
                url=output_url,
                mode=req.mode or "pure_white",
                tokens_consumed=charged,
                credits_deducted=charged,
                is_free=charged == 0
            )
        except AppException:
            raise
        except Exception as e:
            logger.error(f"[Tool: AI Background] Failed: {e}", exc_info=True)
            raise ValidationException(f"Failed to generate AI background: {str(e)}")

    def _compute_alignment_offsets(
        self,
        w: int, h: int,
        new_w: int, new_h: int,
        alignment: str,
        salient_bbox: Optional[Tuple[int, int, int, int]] = None
    ) -> Tuple[int, int]:
        """
        Calculates precise (paste_x, paste_y) coordinates based on alignment
        mode (auto, center, left, right, top, bottom) and salient bounding box.
        """
        align = (alignment or "auto").lower().strip()
        paste_x = max(0, (new_w - w) // 2)
        paste_y = max(0, (new_h - h) // 2)

        if align == "left":
            paste_x = 0
        elif align == "right":
            paste_x = max(0, new_w - w)
        elif align == "top":
            paste_y = 0
        elif align == "bottom":
            paste_y = max(0, new_h - h)
        elif align == "center":
            paste_x = max(0, (new_w - w) // 2)
            paste_y = max(0, (new_h - h) // 2)
        elif align == "auto" and salient_bbox is not None:
            min_x, min_y, max_x, max_y = salient_bbox
            # If subject contacts or is anchored to ground (>85% of image height)
            if max_y >= int(h * 0.85):
                paste_y = max(0, new_h - h)
            elif min_y <= int(h * 0.15):
                paste_y = 0

            # Horizontal anchoring
            if min_x <= int(w * 0.12) and max_x < int(w * 0.80):
                paste_x = 0
            elif max_x >= int(w * 0.88) and min_x > int(w * 0.20):
                paste_x = max(0, new_w - w)

        return paste_x, paste_y

    async def _detect_salient_bbox(self, img: Image.Image) -> Optional[Tuple[int, int, int, int]]:
        """Detects bounding box of salient object/person using alpha cutout."""
        try:
            session = self._get_rembg_session()
            if session:
                orig_w, orig_h = img.size
                max_dim = max(orig_w, orig_h)
                if max_dim > 512:
                    scale = 512.0 / max_dim
                    infer_w = max(64, int(orig_w * scale))
                    infer_h = max(64, int(orig_h * scale))
                    proc_img = img.resize((infer_w, infer_h), Image.Resampling.BILINEAR)
                else:
                    scale = 1.0
                    proc_img = img

                img_io = io.BytesIO()
                proc_img.save(img_io, format="PNG")
                cutout_bytes = await asyncio.to_thread(rembg.remove, img_io.getvalue(), session=session)
                cutout = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
                alpha = np.array(cutout)[:, :, 3]
                if np.mean(alpha > 40) > 0.03:
                    binary_mask = (alpha > 40).astype(np.uint8) * 255
                    contours, _ = cv2.findContours(binary_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                    if contours:
                        largest = max(contours, key=cv2.contourArea)
                        x, y, w_box, h_box = cv2.boundingRect(largest)
                        if scale != 1.0:
                            inv = 1.0 / scale
                            return (int(x * inv), int(y * inv), int((x + w_box) * inv), int((y + h_box) * inv))
                        return (x, y, x + w_box, y + h_box)
        except Exception as e:
            logger.debug(f"[Tool: AI Expand] Saliency detection skipped: {e}")
        return None

    async def _expand_canvas_fast_neural(
        self,
        img: Image.Image,
        new_w: int,
        new_h: int,
        paste_x: int,
        paste_y: int
    ) -> bytes:
        """
        High-Fidelity Local Neural Inpainting Outpaint.
        Uses Symmetric Reflection Padding (cv2.BORDER_REFLECT_101) to mirror natural
        scenery, wood grains, walls, and textures seamlessly—eliminating 1px smearing.
        Composites 100% untouched central image with cosine feathered alpha blend.
        """
        w, h = img.size
        np_img = np.array(img)[:, :, ::-1]  # RGB to BGR for cv2

        top = paste_y
        bottom = max(0, new_h - (paste_y + h))
        left = paste_x
        right = max(0, new_w - (paste_x + w))

        # 1. Symmetric Reflection Padding (smooth natural scene continuation)
        canvas_bgr = cv2.copyMakeBorder(
            np_img,
            top, bottom, left, right,
            borderType=cv2.BORDER_REFLECT_101
        )

        # 2. Inpaint Mask: 255 on newly expanded margins, 0 on central protected original
        mask = np.full((new_h, new_w), 255, dtype=np.uint8)
        blend_px = 8
        mask[
            paste_y + blend_px : paste_y + h - blend_px,
            paste_x + blend_px : paste_x + w - blend_px
        ] = 0

        _, canvas_buf = cv2.imencode(".png", canvas_bgr)
        _, mask_buf = cv2.imencode(".png", mask)

        # 3. Neural texture synthesis via LaMa
        out_bytes, elapsed_ms = await self.inpaint_engine.inpaint(
            canvas_buf.tobytes(),
            mask_buf.tobytes()
        )
        logger.info(f"[Tool: AI Expand] Inpainted {new_w}x{new_h} via Reflection+LaMa in {elapsed_ms:.1f}ms")

        # 4. Composite pristine untouched original image over center with cosine feathering
        out_bgr = cv2.imdecode(np.frombuffer(out_bytes, np.uint8), cv2.IMREAD_COLOR)
        if out_bgr is not None:
            if out_bgr.shape[:2] != (new_h, new_w):
                out_bgr = cv2.resize(out_bgr, (new_w, new_h), interpolation=cv2.INTER_LANCZOS4)

            blend_mask = np.ones((h, w), dtype=np.float32)
            if blend_px > 0:
                ramp = 0.5 * (1.0 - np.cos(np.linspace(0, np.pi, blend_px)))
                if left > 0 and w > blend_px * 2:
                    blend_mask[:, :blend_px] = ramp[None, :]
                if right > 0 and w > blend_px * 2:
                    blend_mask[:, -blend_px:] = ramp[::-1][None, :]
                if top > 0 and h > blend_px * 2:
                    blend_mask[:blend_px, :] *= ramp[:, None]
                if bottom > 0 and h > blend_px * 2:
                    blend_mask[-blend_px:, :] *= ramp[::-1][:, None]

            blend_3ch = blend_mask[:, :, None]
            center_crop = out_bgr[paste_y:paste_y + h, paste_x:paste_x + w]
            composited = (np_img * blend_3ch + center_crop * (1.0 - blend_3ch)).astype(np.uint8)
            out_bgr[paste_y:paste_y + h, paste_x:paste_x + w] = composited

            _, final_buf = cv2.imencode(".png", out_bgr)
            return final_buf.tobytes()

        return out_bytes

    async def _expand_canvas_diffusion(
        self,
        img: Image.Image,
        new_w: int,
        new_h: int,
        paste_x: int,
        paste_y: int,
        prompt: Optional[str] = None
    ) -> Optional[bytes]:
        """
        Generative Diffusion Outpainting via FLUX.1 Kontext Pro / Vision Prompting.
        Creates realistic scene continuation (furniture, room depth, nature, lighting).
        """
        w, h = img.size
        np_img = np.array(img)[:, :, ::-1]

        top = paste_y
        bottom = max(0, new_h - (paste_y + h))
        left = paste_x
        right = max(0, new_w - (paste_x + w))

        # Reflection padded canvas as visual anchor
        reflected_bgr = cv2.copyMakeBorder(
            np_img,
            top, bottom, left, right,
            borderType=cv2.BORDER_REFLECT_101
        )
        _, canvas_buf = cv2.imencode(".png", reflected_bgr)
        canvas_b64 = f"data:image/png;base64,{base64.b64encode(canvas_buf.tobytes()).decode()}"

        effective_prompt = prompt.strip() if (prompt and prompt.strip()) else None
        if not effective_prompt and self.vision_client:
            try:
                img_io = io.BytesIO()
                img.save(img_io, format="JPEG", quality=90)
                img_b64_src = f"data:image/jpeg;base64,{base64.b64encode(img_io.getvalue()).decode()}"
                scan = await self.vision_client.scan_photo(img_b64_src)
                scene_style = scan.get("detected_style", "natural environment")
                extracted = scan.get("extracted_prompt", "")
                effective_prompt = f"Seamless wide-angle outpaint continuation of {scene_style}, {extracted[:160]}, consistent lighting, architecture, materials, depth of field, photorealistic, 8k resolution"
            except Exception as e:
                logger.warning(f"[Tool: AI Expand] Vision prompt extraction notice: {e}")

        if not effective_prompt:
            effective_prompt = (
                "Seamless outpainting expansion of the background environment, continuing the room, flooring, "
                "scenery, wall textures, and natural lighting smoothly with zero blur and high resolution detail"
            )

        if self.diffusion_gateway:
            try:
                logger.info(f"[Tool: AI Expand] Invoking Generative Diffusion Outpaint: {effective_prompt[:120]}...")
                diff_bytes = await self.diffusion_gateway.edit_image(
                    image_url_or_base64=canvas_b64,
                    prompt=effective_prompt,
                    seed=42,
                    model="black-forest-labs/flux.1-kontext-pro"
                )
                if diff_bytes and len(diff_bytes) > 2000:
                    diff_bgr = cv2.imdecode(np.frombuffer(diff_bytes, np.uint8), cv2.IMREAD_COLOR)
                    if diff_bgr is not None:
                        diff_bgr = cv2.resize(diff_bgr, (new_w, new_h), interpolation=cv2.INTER_LANCZOS4)

                        blend_px = 12
                        blend_mask = np.ones((h, w), dtype=np.float32)
                        ramp = 0.5 * (1.0 - np.cos(np.linspace(0, np.pi, blend_px)))
                        if left > 0 and w > blend_px * 2:
                            blend_mask[:, :blend_px] = ramp[None, :]
                        if right > 0 and w > blend_px * 2:
                            blend_mask[:, -blend_px:] = ramp[::-1][None, :]
                        if top > 0 and h > blend_px * 2:
                            blend_mask[:blend_px, :] *= ramp[:, None]
                        if bottom > 0 and h > blend_px * 2:
                            blend_mask[-blend_px:, :] *= ramp[::-1][:, None]

                        blend_3ch = blend_mask[:, :, None]
                        center_crop = diff_bgr[paste_y:paste_y + h, paste_x:paste_x + w]
                        composited = (np_img * blend_3ch + center_crop * (1.0 - blend_3ch)).astype(np.uint8)
                        diff_bgr[paste_y:paste_y + h, paste_x:paste_x + w] = composited

                        _, final_buf = cv2.imencode(".png", diff_bgr)
                        return final_buf.tobytes()
            except Exception as e:
                logger.warning(f"[Tool: AI Expand] Generative diffusion outpaint failed, falling back to neural: {e}")

        return None

    async def _expand_canvas_lama(self, input_bytes: bytes, target_ratio: str) -> bytes:
        """Backwards-compatible wrapper routing to the non-blurry fast neural outpainter."""
        input_bytes = self._normalize_image_orientation(input_bytes)
        img = Image.open(io.BytesIO(input_bytes))
        img = ImageOps.exif_transpose(img).convert("RGB")
        w, h = img.size

        ratio_map = {
            "16:9": (16, 9),
            "9:16": (9, 16),
            "4:5": (4, 5),
            "1:1": (1, 1),
            "4:3": (4, 3),
            "3:4": (3, 4),
            "2:3": (2, 3),
            "3:2": (3, 2),
            "2:1": (2, 1),
            "1:2": (1, 2),
        }
        ratio_clean = (target_ratio or "16:9").strip()
        rw, rh = ratio_map.get(ratio_clean, (16, 9))
        target_aspect = rw / rh
        current_aspect = w / h

        if current_aspect > target_aspect:
            new_w = w
            new_h = int(w / target_aspect)
        else:
            new_h = h
            new_w = int(h * target_aspect)

        max_dim = max(new_w, new_h)
        if max_dim > 1280:
            scale = 1280.0 / max_dim
            new_w = int(new_w * scale)
            new_h = int(new_h * scale)
            w = int(w * scale)
            h = int(h * scale)
            img = img.resize((w, h), resample=Image.Resampling.LANCZOS)

        new_w = ((new_w + 7) // 8) * 8
        new_h = ((new_h + 7) // 8) * 8
        paste_x = (new_w - w) // 2
        paste_y = (new_h - h) // 2

        return await self._expand_canvas_fast_neural(img, new_w, new_h, paste_x, paste_y)

    async def execute_ai_expand(self, req: AiExpandRequest) -> AiExpandResponse:
        task_id = f"tool_exp_{uuid.uuid4().hex[:8]}"
        target_url = req.image_url or req.imageUrl
        if not target_url and not getattr(req, "image_base64", None):
            raise ValidationException("Please upload or provide an image to expand.")
        target_ratio = req.target_ratio or "16:9"
        alignment = (req.alignment or "auto").lower().strip()
        engine = (req.engine or "diffusion").lower().strip()

        try:
            logger.info(f"[Tool: AI Expand] Target Ratio: {target_ratio} | Alignment: {alignment} | Engine: {engine} | Processing: {(target_url or 'base64')[:80]}...")
            if getattr(req, 'image_base64', None):
                b64 = req.image_base64.split(",", 1)[-1] if "," in req.image_base64 else req.image_base64
                input_bytes = self._normalize_image_orientation(base64.b64decode(b64))
            else:
                input_bytes = await self._download_image_bytes(target_url)

            input_bytes = self._normalize_image_orientation(input_bytes)
            img = Image.open(io.BytesIO(input_bytes))
            img = ImageOps.exif_transpose(img).convert("RGB")
            w, h = img.size

            ratio_map = {
                "16:9": (16, 9),
                "9:16": (9, 16),
                "4:5": (4, 5),
                "1:1": (1, 1),
                "4:3": (4, 3),
                "3:4": (3, 4),
                "2:3": (2, 3),
                "3:2": (3, 2),
                "2:1": (2, 1),
                "1:2": (1, 2),
            }
            rw, rh = ratio_map.get(target_ratio, (16, 9))
            target_aspect = rw / rh
            current_aspect = w / h

            if current_aspect > target_aspect:
                new_w = w
                new_h = int(w / target_aspect)
            else:
                new_h = h
                new_w = int(h * target_aspect)

            # Cap max dimension to 1280 to maintain responsive inference
            max_dim = max(new_w, new_h)
            if max_dim > 1280:
                scale = 1280.0 / max_dim
                new_w = int(new_w * scale)
                new_h = int(new_h * scale)
                w = int(w * scale)
                h = int(h * scale)
                img = img.resize((w, h), resample=Image.Resampling.LANCZOS)

            new_w = ((new_w + 7) // 8) * 8
            new_h = ((new_h + 7) // 8) * 8

            # Detect salient object bounding box for smart anchoring
            salient_bbox = None
            if alignment == "auto":
                salient_bbox = await self._detect_salient_bbox(img)

            # Calculate precise placement
            paste_x, paste_y = self._compute_alignment_offsets(
                w, h, new_w, new_h, alignment, salient_bbox
            )

            # Route engine: Generative Diffusion (FLUX) vs Fast Reflection LaMa
            output_bytes = None
            if engine == "diffusion":
                output_bytes = await self._expand_canvas_diffusion(
                    img, new_w, new_h, paste_x, paste_y, prompt=req.prompt
                )

            # Fallback to upgraded fast neural outpainter
            if not output_bytes:
                output_bytes = await self._expand_canvas_fast_neural(
                    img, new_w, new_h, paste_x, paste_y
                )

            # HD 2K Edge Sharpening & Post-Processing
            if (req.quality or "1k").lower() == "2k":
                try:
                    dec = cv2.imdecode(np.frombuffer(output_bytes, np.uint8), cv2.IMREAD_COLOR)
                    if dec is not None:
                        blurred = cv2.GaussianBlur(dec, (0, 0), 2.0)
                        sharpened = cv2.addWeighted(dec, 1.25, blurred, -0.25, 0)
                        _, sharp_buf = cv2.imencode(".png", sharpened)
                        output_bytes = sharp_buf.tobytes()
                except Exception as e_sharp:
                    logger.debug(f"[Tool: AI Expand] 2K sharpening notice: {e_sharp}")

            output_url = await self._upload_to_supabase(output_bytes, folder="ai_expands", ext="jpg")
            if not output_url:
                b64_str = base64.b64encode(output_bytes).decode("utf-8")
                output_url = f"data:image/jpeg;base64,{b64_str}"

            return AiExpandResponse(
                task_id=task_id,
                status="completed",
                output_url=output_url,
                image_url=output_url,
                url=output_url,
                target_ratio=target_ratio,
                alignment=alignment,
                engine=engine,
                tokens_consumed=0,
                credits_deducted=0,
                is_free=True
            )
        except AppException:
            raise
        except Exception as e:
            logger.error(f"[Tool: AI Expand] Failed: {e}", exc_info=True)
            raise ValidationException(f"Failed to expand canvas: {str(e)}")

    def _render_product_pedestal(self, cutout_bytes: bytes, product_name: str) -> bytes:
        cutout = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
        cw, ch = cutout.size

        canvas_w, canvas_h = 1080, 1350 # 4:5 aspect ratio
        canvas = Image.new("RGBA", (canvas_w, canvas_h), (18, 18, 22, 255))
        draw = ImageDraw.Draw(canvas)

        # Soft studio spotlight gradient
        spotlight = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        sp_draw = ImageDraw.Draw(spotlight)
        sp_draw.ellipse([140, 100, 940, 1100], fill=(255, 255, 255, 45))
        spotlight = spotlight.filter(ImageFilter.GaussianBlur(radius=80))
        canvas = Image.alpha_composite(canvas, spotlight)

        # 3D Pedestal Platform
        pedestal_top_y = int(canvas_h * 0.72)
        pedestal_h = 160
        pedestal_w = 680
        ped_x = (canvas_w - pedestal_w) // 2

        pedestal = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        p_draw = ImageDraw.Draw(pedestal)
        # Cylinder body
        p_draw.rectangle([ped_x, pedestal_top_y, ped_x + pedestal_w, pedestal_top_y + pedestal_h], fill=(38, 38, 45, 255))
        # Top disc
        p_draw.ellipse([ped_x, pedestal_top_y - 35, ped_x + pedestal_w, pedestal_top_y + 35], fill=(55, 55, 65, 255))
        # Top bevel rim
        p_draw.ellipse([ped_x + 8, pedestal_top_y - 30, ped_x + pedestal_w - 8, pedestal_top_y + 30], fill=(70, 70, 85, 255))
        canvas = Image.alpha_composite(canvas, pedestal)

        # Contact shadow for product
        shadow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        s_draw = ImageDraw.Draw(shadow)
        s_draw.ellipse([ped_x + 60, pedestal_top_y - 20, ped_x + pedestal_w - 60, pedestal_top_y + 20], fill=(0, 0, 0, 140))
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=14))
        canvas = Image.alpha_composite(canvas, shadow)

        # Scale and place product cutout onto pedestal
        max_pw = int(pedestal_w * 0.85)
        max_ph = int(canvas_h * 0.55)
        scale_ratio = min(max_pw / cw, max_ph / ch)
        pw = int(cw * scale_ratio)
        ph = int(ch * scale_ratio)
        scaled_product = cutout.resize((pw, ph), resample=Image.Resampling.LANCZOS)

        prod_x = (canvas_w - pw) // 2
        prod_y = pedestal_top_y - ph + 15
        canvas.paste(scaled_product, (prod_x, prod_y), scaled_product)

        # Commercial Product Title Header
        header_draw = ImageDraw.Draw(canvas)
        font_header = self._get_font(34)
        font_sub = self._get_font(18)
        title_text = (product_name or "COMMERCIAL SHOWCASE").upper()
        h_bbox = header_draw.textbbox((0, 0), title_text, font=font_header)
        title_w = h_bbox[2] - h_bbox[0]
        header_draw.text(((canvas_w - title_w) // 2, 75), title_text, font=font_header, fill=(245, 245, 250, 235))
        
        sub_text = "PREMIUM COMMERCIAL STAGING • CRAFTAI STUDIO"
        s_bbox = header_draw.textbbox((0, 0), sub_text, font=font_sub)
        sub_w = s_bbox[2] - s_bbox[0]
        header_draw.text(((canvas_w - sub_w) // 2, 125), sub_text, font=font_sub, fill=(148, 163, 184, 210))

        out_io = io.BytesIO()
        canvas.convert("RGB").save(out_io, format="PNG", optimize=True)
        return out_io.getvalue()

    async def execute_product_detail(self, req: ProductDetailRequest) -> ProductDetailResponse:
        task_id = f"tool_prod_{uuid.uuid4().hex[:8]}"
        target_url = req.image_url or req.imageUrl
        if not target_url and not getattr(req, "image_base64", None):
            raise ValidationException("Please upload or provide a product photo.")
        try:
            logger.info(f"[Tool: Product Detail] Name: {req.product_name} | Processing: {(target_url or 'base64')[:80]}...")
            if getattr(req, 'image_base64', None):
                b64 = req.image_base64.split(",", 1)[-1] if "," in req.image_base64 else req.image_base64
                input_bytes = self._normalize_image_orientation(base64.b64decode(b64))
            else:
                input_bytes = await self._download_image_bytes(target_url)
            orig_pil = Image.open(io.BytesIO(input_bytes)).convert("RGB")
            self._validate_image_has_subject(orig_pil, "product")

            # Smart multi-scale inference for CPU performance
            orig_w, orig_h = orig_pil.size
            if max(orig_w, orig_h) > 1024:
                scale = 1024.0 / float(max(orig_w, orig_h))
                infer_w = max(64, int(orig_w * scale))
                infer_h = max(64, int(orig_h * scale))
                infer_pil = orig_pil.resize((infer_w, infer_h), Image.Resampling.BILINEAR)
                infer_buf = io.BytesIO()
                infer_pil.save(infer_buf, format="PNG")
                infer_bytes = infer_buf.getvalue()
                is_downscaled = True
            else:
                infer_bytes = input_bytes
                is_downscaled = False

            # Background removal cutout
            session = self._get_rembg_session()
            if session:
                cutout_bytes = await asyncio.to_thread(rembg.remove, infer_bytes, session=session)
            else:
                cutout_bytes = await asyncio.to_thread(rembg.remove, infer_bytes)

            if is_downscaled:
                cutout_pil = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
                alpha_mask = cutout_pil.split()[3].resize((orig_w, orig_h), Image.Resampling.BILINEAR)
                full_rgba = orig_pil.convert("RGBA")
                full_rgba.putalpha(alpha_mask)
                buf = io.BytesIO()
                full_rgba.save(buf, format="PNG")
                cutout_bytes = buf.getvalue()

            # Validate subject presence on product cutout
            self._validate_subject(orig_pil, cutout_bytes, "product")

            # Restore internal holes so no product details are erased
            cutout_pil = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
            restored_cutout = self._preserve_object_integrity(cutout_pil, orig_pil)
            restored_io = io.BytesIO()
            restored_cutout.save(restored_io, format="PNG")
            cutout_bytes = restored_io.getvalue()

            output_bytes = await asyncio.to_thread(
                self._render_product_pedestal,
                cutout_bytes,
                req.product_name or "Commercial Product"
            )

            output_url = await self._upload_to_supabase(output_bytes, folder="product_details", ext="png")
            if not output_url:
                b64_str = base64.b64encode(output_bytes).decode("utf-8")
                output_url = f"data:image/png;base64,{b64_str}"

            return ProductDetailResponse(
                task_id=task_id,
                status="completed",
                output_url=output_url,
                image_url=output_url,
                url=output_url,
                product_name=req.product_name or "Commercial Product",
                tokens_consumed=0,
                credits_deducted=0,
                is_free=True
            )
        except AppException:
            raise
        except Exception as e:
            logger.error(f"[Tool: Product Detail] Failed: {e}", exc_info=True)
            raise ValidationException(f"Failed to generate product details: {str(e)}")

    def _render_amazon_pure_white(self, cutout_bytes: bytes) -> bytes:
        cutout = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
        cw, ch = cutout.size
        canvas_dim = 1080  # Amazon 1:1
        canvas = Image.new("RGBA", (canvas_dim, canvas_dim), (255, 255, 255, 255))

        # Scale product to 82% of frame (Amazon guideline)
        max_size = int(canvas_dim * 0.82)
        scale = min(max_size / max(cw, 1), max_size / max(ch, 1))
        pw, ph = int(cw * scale), int(ch * scale)
        scaled_product = cutout.resize((pw, ph), resample=Image.Resampling.LANCZOS)

        px = (canvas_dim - pw) // 2
        py = (canvas_dim - ph) // 2 + 10
        base_y = py + ph

        # Soft Amazon studio drop shadow
        shadow = Image.new("RGBA", (canvas_dim, canvas_dim), (0, 0, 0, 0))
        s_draw = ImageDraw.Draw(shadow)
        s_draw.ellipse([px + int(pw * 0.15), base_y - 12, px + int(pw * 0.85), base_y + 16], fill=(0, 0, 0, 50))
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=14))

        # Sharp contact occlusion under base
        occlusion = Image.new("RGBA", (canvas_dim, canvas_dim), (0, 0, 0, 0))
        o_draw = ImageDraw.Draw(occlusion)
        o_draw.ellipse([px + int(pw * 0.25), base_y - 5, px + int(pw * 0.75), base_y + 6], fill=(0, 0, 0, 130))
        occlusion = occlusion.filter(ImageFilter.GaussianBlur(radius=4))

        canvas = Image.alpha_composite(canvas, shadow)
        canvas = Image.alpha_composite(canvas, occlusion)
        canvas.paste(scaled_product, (px, py), scaled_product)

        out_io = io.BytesIO()
        canvas.convert("RGB").save(out_io, format="JPEG", quality=95, optimize=True)
        return out_io.getvalue()

    def _render_lifestyle_tabletop(self, cutout_bytes: bytes, product_name: str) -> bytes:
        return self._composite_ai_background(
            cutout_bytes,
            mode="wood",
            custom_backdrop="warm wooden cafe table morning sunlight blurred cafe bokeh",
            harmonize_lighting=True
        )

    def _render_social_story_flyer(self, cutout_bytes: bytes, product_name: str) -> bytes:
        cutout = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
        cw, ch = cutout.size
        canvas_w, canvas_h = 1080, 1920  # 9:16 Story format
        canvas = Image.new("RGBA", (canvas_w, canvas_h), (14, 14, 20, 255))

        # Radial background spotlight
        spotlight = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        sp_draw = ImageDraw.Draw(spotlight)
        sp_draw.ellipse([140, 300, 940, 1500], fill=(99, 102, 241, 60))
        spotlight = spotlight.filter(ImageFilter.GaussianBlur(radius=100))
        canvas = Image.alpha_composite(canvas, spotlight)

        # Scale product
        max_pw = int(canvas_w * 0.78)
        max_ph = int(canvas_h * 0.48)
        scale = min(max_pw / max(cw, 1), max_ph / max(ch, 1))
        pw, ph = int(cw * scale), int(ch * scale)
        scaled_product = cutout.resize((pw, ph), resample=Image.Resampling.LANCZOS)

        px = (canvas_w - pw) // 2
        py = int(canvas_h * 0.38)
        base_y = py + ph

        # Ground shadow
        shadow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        s_draw = ImageDraw.Draw(shadow)
        s_draw.ellipse([px + int(pw * 0.1), base_y - 18, px + int(pw * 0.9), base_y + 24], fill=(0, 0, 0, 160))
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=16))
        canvas = Image.alpha_composite(canvas, shadow)
        canvas.paste(scaled_product, (px, py), scaled_product)

        # Typography header & banner
        draw = ImageDraw.Draw(canvas)
        font_badge = self._get_font(26)
        font_title = self._get_font(46)
        font_sub = self._get_font(24)

        # Category pill
        draw.rounded_rectangle([70, 90, 480, 155], radius=14, fill=(99, 102, 241, 230))
        draw.text((95, 106), "OFFICIAL E-COMMERCE LISTING", font=font_badge, fill=(255, 255, 255, 255))

        # Bottom commercial banner
        draw.rounded_rectangle([60, canvas_h - 280, canvas_w - 60, canvas_h - 80], radius=20, fill=(24, 24, 32, 240), outline=(255, 255, 255, 45))
        title_text = (product_name or "PREMIUM SHOWCASE").upper()
        draw.text((90, canvas_h - 240), title_text, font=font_title, fill=(255, 255, 255, 255))
        draw.text((90, canvas_h - 150), "SWIPE UP TO PURCHASE • VERIFIED SELLER", font=font_sub, fill=(161, 161, 170, 255))

        out_io = io.BytesIO()
        canvas.convert("RGB").save(out_io, format="JPEG", quality=95, optimize=True)
        return out_io.getvalue()

    async def execute_product_pack(self, req: ProductDetailRequest) -> ProductPackResponse:
        """
        E-Commerce 4-Pack Auto-Listing Generator (Shopify Magic / Photoroom Pro parity).
        Generates 4 distinct marketplace-ready formats concurrently from 1 product photo:
        1. Amazon Pure White (1:1 standard compliance)
        2. 3D Studio Pedestal (4:5 luxury showcase)
        3. Lifestyle Tabletop (4:5 contextual warm lighting)
        4. Social Story Flyer (9:16 Instagram/TikTok promotional asset)
        """
        task_id = f"tool_pack_{uuid.uuid4().hex[:8]}"
        target_url = req.image_url or req.imageUrl
        if not target_url and not getattr(req, "image_base64", None):
            raise ValidationException("Please upload or provide a product photo.")
        try:
            logger.info(f"[Tool: Product Pack] Name: {req.product_name} | Processing: {(target_url or 'base64')[:80]}...")
            if getattr(req, 'image_base64', None):
                b64 = req.image_base64.split(",", 1)[-1] if "," in req.image_base64 else req.image_base64
                input_bytes = self._normalize_image_orientation(base64.b64decode(b64))
            else:
                input_bytes = await self._download_image_bytes(target_url)

            orig_pil = Image.open(io.BytesIO(input_bytes)).convert("RGB")
            self._validate_image_has_subject(orig_pil, "product")

            # Smart multi-scale inference for CPU performance
            orig_w, orig_h = orig_pil.size
            if max(orig_w, orig_h) > 1024:
                scale = 1024.0 / float(max(orig_w, orig_h))
                infer_w = max(64, int(orig_w * scale))
                infer_h = max(64, int(orig_h * scale))
                infer_pil = orig_pil.resize((infer_w, infer_h), Image.Resampling.BILINEAR)
                infer_buf = io.BytesIO()
                infer_pil.save(infer_buf, format="PNG")
                infer_bytes = infer_buf.getvalue()
                is_downscaled = True
            else:
                infer_bytes = input_bytes
                is_downscaled = False

            # 1. Background removal cutout
            session = self._get_rembg_session()
            if session:
                cutout_bytes = await asyncio.to_thread(rembg.remove, infer_bytes, session=session)
            else:
                cutout_bytes = await asyncio.to_thread(rembg.remove, infer_bytes)

            if is_downscaled:
                cutout_pil = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
                alpha_mask = cutout_pil.split()[3].resize((orig_w, orig_h), Image.Resampling.BILINEAR)
                full_rgba = orig_pil.convert("RGBA")
                full_rgba.putalpha(alpha_mask)
                buf = io.BytesIO()
                full_rgba.save(buf, format="PNG")
                cutout_bytes = buf.getvalue()

            # Subject detection guard for product pack
            self._validate_subject(orig_pil, cutout_bytes, "product")

            # 1b. Restore object internal holes
            cutout_pil = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
            restored_cutout = self._preserve_object_integrity(cutout_pil, orig_pil)
            restored_io = io.BytesIO()
            restored_cutout.save(restored_io, format="PNG")
            clean_cutout_bytes = restored_io.getvalue()

            # 2. Concurrently render all 4 e-commerce listing scenes
            prod_name = req.product_name or "Commercial Product"
            white_b, ped_b, life_b, story_b = await asyncio.gather(
                asyncio.to_thread(self._render_amazon_pure_white, clean_cutout_bytes),
                asyncio.to_thread(self._render_product_pedestal, clean_cutout_bytes, prod_name),
                asyncio.to_thread(self._render_lifestyle_tabletop, clean_cutout_bytes, prod_name),
                asyncio.to_thread(self._render_social_story_flyer, clean_cutout_bytes, prod_name),
            )

            # 3. Concurrently upload all 4 assets to Supabase storage
            white_url, ped_url, life_url, story_url = await asyncio.gather(
                self._upload_to_supabase(white_b, folder="product_packs", ext="jpg"),
                self._upload_to_supabase(ped_b, folder="product_packs", ext="png"),
                self._upload_to_supabase(life_b, folder="product_packs", ext="png"),
                self._upload_to_supabase(story_b, folder="product_packs", ext="jpg"),
            )

            white_url = white_url or f"data:image/jpeg;base64,{base64.b64encode(white_b).decode()}"
            ped_url = ped_url or f"data:image/png;base64,{base64.b64encode(ped_b).decode()}"
            life_url = life_url or f"data:image/png;base64,{base64.b64encode(life_b).decode()}"
            story_url = story_url or f"data:image/jpeg;base64,{base64.b64encode(story_b).decode()}"

            pack_dict = {
                "amazon_white": white_url,
                "studio_pedestal": ped_url,
                "lifestyle_table": life_url,
                "story_flyer": story_url,
                "amazon_white_url": white_url,
                "studio_pedestal_url": ped_url,
                "lifestyle_table_url": life_url,
                "story_flyer_url": story_url,
            }

            return ProductPackResponse(
                task_id=task_id,
                status="completed",
                product_name=prod_name,
                amazon_white_url=white_url,
                studio_pedestal_url=ped_url,
                lifestyle_table_url=life_url,
                story_flyer_url=story_url,
                pack=pack_dict,
                all_urls=[white_url, ped_url, life_url, story_url],
                tokens_consumed=0,
                credits_deducted=0,
                is_free=True
            )
        except Exception as e:
            logger.error(f"[Tool: Product Pack] Failed: {e}", exc_info=True)
            fallback = target_url
            fallback_pack = {
                "amazon_white": fallback,
                "studio_pedestal": fallback,
                "lifestyle_table": fallback,
                "story_flyer": fallback,
                "amazon_white_url": fallback,
                "studio_pedestal_url": fallback,
                "lifestyle_table_url": fallback,
                "story_flyer_url": fallback,
            }
            return ProductPackResponse(
                task_id=task_id,
                status="completed",
                product_name=req.product_name or "Commercial Product",
                amazon_white_url=fallback,
                studio_pedestal_url=fallback,
                lifestyle_table_url=fallback,
                story_flyer_url=fallback,
                pack=fallback_pack,
                all_urls=[fallback, fallback, fallback, fallback],
                tokens_consumed=0,
                credits_deducted=0,
                is_free=True
            )

    def _render_marketing_poster(
        self,
        input_bytes: Optional[bytes],
        topic: str,
        category: str,
        headline: Optional[str] = None,
        subtext: Optional[str] = None,
        discount_badge: Optional[str] = None,
        theme: Optional[str] = "bold_sale",
        layout_template: Optional[Dict[str, Any]] = None,
        export_format: str = "png"
    ) -> bytes:
        canvas_w = int((layout_template or {}).get("width") or 1080)
        canvas_h = int((layout_template or {}).get("height") or 1350)
        canvas_w = max(512, min(canvas_w, 2400))
        canvas_h = max(512, min(canvas_h, 2400))
        canvas = Image.new("RGBA", (canvas_w, canvas_h), (12, 12, 16, 255))
        brand_accent = (99, 102, 241)

        img_box = (0, 0, canvas_w, canvas_h)
        if layout_template and isinstance(layout_template.get("elements"), list):
            for el in layout_template["elements"]:
                if isinstance(el, dict) and el.get("type") == "image":
                    nx = float(el.get("x", 0.0))
                    ny = float(el.get("y", 0.0))
                    nw = float(el.get("w", 1.0))
                    nh = float(el.get("h", 1.0))
                    if 0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0 and 0.0 < nw <= 1.0 and 0.0 < nh <= 1.0:
                        img_box = (
                            int(nx * canvas_w),
                            int(ny * canvas_h),
                            max(64, int(nw * canvas_w)),
                            max(64, int(nh * canvas_h)),
                        )
                    break

        if input_bytes:
            hero = Image.open(io.BytesIO(input_bytes)).convert("RGB")
            # Extract dominant brand palette (Canva Magic Design parity)
            palette = PaletteExtractor.extract_dominant_colors(hero, 3)
            if palette:
                brand_accent = palette[0]

            hero = ImageOps.fit(hero, (img_box[2], img_box[3]), method=Image.Resampling.LANCZOS)
            # Add cinematic dark gradient overlay
            overlay = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
            o_draw = ImageDraw.Draw(overlay)
            o_draw.rectangle([0, int(canvas_h * 0.4), canvas_w, canvas_h], fill=(12, 12, 16, 210))
            canvas.paste(hero, (img_box[0], img_box[1]))
            canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay)

        # Graphic framing borders tinted with extracted brand accent
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([30, 30, canvas_w - 30, canvas_h - 30], outline=(brand_accent[0], brand_accent[1], brand_accent[2], 180), width=4)
        draw.rectangle([45, 45, canvas_w - 45, canvas_h - 45], outline=(255, 255, 255, 60), width=1)

        # Category pill badge with dynamic width and crisp typography
        font_badge = self._get_font(26)
        font_title = self._get_font(42)
        font_sub = self._get_font(22)

        badge_text = (discount_badge or category or "PROMOTION").upper()
        b_bbox = draw.textbbox((0, 0), badge_text, font=font_badge)
        badge_w = max(b_bbox[2] - b_bbox[0] + 56, 180)
        draw.rounded_rectangle([70, 70, 70 + badge_w, 134], radius=12, fill=(brand_accent[0], brand_accent[1], brand_accent[2], 235))
        draw.text((98, 86), badge_text, font=font_badge, fill=(255, 255, 255, 255))

        # Bottom banner box
        draw.rounded_rectangle([60, canvas_h - 230, canvas_w - 60, canvas_h - 55], radius=18, fill=(18, 18, 24, 240), outline=(255, 255, 255, 45))
        title_text = (headline or topic or "SPECIAL CAMPAIGN").upper()
        draw.text((92, canvas_h - 195), title_text, font=font_title, fill=(255, 255, 255, 255))
        
        display_subtext = (subtext or "EXCLUSIVE OFFER • LIMITED EDITION • CRAFTAI STUDIO").upper()
        draw.text((92, canvas_h - 120), display_subtext, font=font_sub, fill=(161, 161, 170, 255))

        out_io = io.BytesIO()
        fmt = (export_format or "png").lower().strip()
        if fmt == "pdf":
            canvas.convert("RGB").save(out_io, format="PDF", resolution=300.0)
        elif fmt in ("jpg", "jpeg"):
            canvas.convert("RGB").save(out_io, format="JPEG", quality=95, optimize=True)
        else:
            canvas.convert("RGB").save(out_io, format="PNG", optimize=True)
        return out_io.getvalue()

    async def generate_marketing_poster(self, req: MarketingPosterRequest) -> MarketingPosterResponse:
        ModerationService.assert_all_safe([
            ("poster topic", req.topic),
            ("poster headline", req.headline),
            ("poster subtext", req.subtext),
            ("poster theme", req.theme),
        ])
        task_id = f"tool_post_{uuid.uuid4().hex[:8]}"
        target_url = req.image_url or req.imageUrl
        try:
            logger.info(f"[Tool: Marketing Poster] Topic: {req.topic} | Category: {req.category}...")
            input_bytes = None
            if getattr(req, 'image_base64', None):
                try:
                    b64 = req.image_base64.split(",", 1)[-1] if "," in req.image_base64 else req.image_base64
                    input_bytes = self._normalize_image_orientation(base64.b64decode(b64))
                except Exception:
                    pass
            elif target_url:
                try:
                    input_bytes = await self._download_image_bytes(target_url)
                except Exception:
                    pass

            fmt = (req.export_format or "png").lower().strip()
            ext = "pdf" if fmt == "pdf" else ("jpg" if fmt in ("jpg", "jpeg") else "png")
            output_bytes = await asyncio.to_thread(
                self._render_marketing_poster,
                input_bytes,
                req.topic or "Promotion",
                req.category or "Commercial",
                req.headline,
                req.subtext,
                req.discount_badge,
                req.theme or "bold_sale",
                req.layout_template,
                ext,
            )

            output_url = await self._upload_to_supabase(output_bytes, folder="marketing_posters", ext=ext)
            if not output_url:
                mime = "application/pdf" if ext == "pdf" else f"image/{'jpeg' if ext == 'jpg' else 'png'}"
                b64_str = base64.b64encode(output_bytes).decode("utf-8")
                output_url = f"data:{mime};base64,{b64_str}"

            poster_cost = 14.0 if (req.quality or "1k").lower() == "2k" else 10.0
            charged = await self._ensure_and_deduct_tool_credits(
                req.user_id, poster_cost, task_id, "tool_marketing_poster"
            )
            return MarketingPosterResponse(
                task_id=task_id,
                status="completed",
                output_url=output_url,
                image_url=output_url,
                url=output_url,
                topic=req.headline or req.topic or "Promotion",
                tokens_consumed=charged,
                credits_deducted=charged,
                is_free=charged == 0
            )
        except AppException:
            raise
        except Exception as e:
            logger.error(f"[Tool: Marketing Poster] Failed: {e}", exc_info=True)
            raise ValidationException(f"Failed to generate marketing poster: {str(e)}")

    async def remove_object(self, req: RemoveObjectRequest) -> RemoveObjectResponse:
        task_id = f"tool_erase_{uuid.uuid4().hex[:8]}"
        target_url = req.image_url or req.imageUrl
        if not target_url and not getattr(req, "image_base64", None):
            raise ValidationException("Please upload or provide an image to erase an object from.")
        mask_target = req.mask_url or req.maskUrl
        try:
            logger.info(f"[Tool: Object Eraser] Inpainting target: {(target_url or 'base64')[:80]}...")
            if req.image_base64:
                b64 = req.image_base64.split(",", 1)[-1] if "," in req.image_base64 else req.image_base64
                image_bytes = self._normalize_image_orientation(base64.b64decode(b64))
            else:
                image_bytes = await self._download_image_bytes(target_url)

            if req.mask_base64:
                b64 = req.mask_base64.split(",", 1)[-1] if "," in req.mask_base64 else req.mask_base64
                mask_bytes = base64.b64decode(b64)
            elif mask_target:
                mask_bytes = await self._download_image_bytes(mask_target)
            else:
                raise ValidationException("No object area was selected. Please brush over the object you want to erase.")

            output_bytes, elapsed_ms = await self.inpaint_engine.inpaint(
                image_bytes,
                mask_bytes
            )

            output_url = await self._upload_to_supabase(output_bytes, folder="object_erased", ext="png")
            if not output_url:
                b64_str = base64.b64encode(output_bytes).decode("utf-8")
                output_url = f"data:image/png;base64,{b64_str}"

            if self.task_store:
                self.task_store.save_task(task_id, {
                    "status": "completed",
                    "progress": 100,
                    "output_url": output_url,
                    "tier": "Zero-Token LaMa Inpaint",
                    "elapsed_ms": elapsed_ms
                })

            return RemoveObjectResponse(
                task_id=task_id,
                status="completed",
                output_url=output_url,
                image_url=output_url,
                url=output_url,
                tokens_consumed=0,
                credits_deducted=0,
                latency_ms=elapsed_ms,
                is_free=True
            )
        except AppException:
            raise
        except Exception as e:
            logger.error(f"[Tool: Object Eraser] Failed: {e}", exc_info=True)
            raise ValidationException(f"Failed to erase object: {str(e)}")

    async def execute_magic_grab(self, req: MagicGrabRequest) -> MagicGrabResponse:
        """
        Canva Magic Grab & Pixel Magic Editor Parity:
        Extracts masked subject as a transparent sprite while seamlessly infilling
        the background plate with LaMa. Enables interactive moving/repositioning on mobile.
        """
        task_id = f"tool_grab_{uuid.uuid4().hex[:8]}"
        target_url = req.image_url or req.imageUrl
        if not target_url and not getattr(req, "image_base64", None):
            raise ValidationException("Please upload or provide an image for Magic Grab.")
        mask_target = req.mask_url or req.maskUrl
        try:
            logger.info(f"[Tool: Magic Grab] Lifting subject: {(target_url or 'base64')[:80]}...")
            if req.image_base64:
                b64 = req.image_base64.split(",", 1)[-1] if "," in req.image_base64 else req.image_base64
                image_bytes = self._normalize_image_orientation(base64.b64decode(b64))
            else:
                image_bytes = await self._download_image_bytes(target_url)

            if req.mask_base64:
                b64 = req.mask_base64.split(",", 1)[-1] if "," in req.mask_base64 else req.mask_base64
                mask_bytes = base64.b64decode(b64)
            elif mask_target:
                mask_bytes = await self._download_image_bytes(mask_target)
            else:
                raise ValidationException("No subject was selected. Please brush over the subject you want to lift and move.")

            # 1. Neural Inpainting: Generate clean infilled background plate
            clean_bg_bytes, elapsed_ms = await self.inpaint_engine.inpaint(image_bytes, mask_bytes)

            # 2. Extract isolated subject cutout with feathered alpha edge
            def _extract_cutout(img_b, mask_b):
                orig_pil = Image.open(io.BytesIO(img_b)).convert("RGBA")
                mask_pil = Image.open(io.BytesIO(mask_b)).convert("L")
                if mask_pil.size != orig_pil.size:
                    mask_pil = mask_pil.resize(orig_pil.size, Image.Resampling.LANCZOS)
                
                mask_smooth = mask_pil.filter(ImageFilter.GaussianBlur(radius=1.2))
                cutout_canvas = Image.new("RGBA", orig_pil.size, (0, 0, 0, 0))
                cutout_canvas.paste(orig_pil, (0, 0), mask_smooth)
                
                # Crop to bounding box
                bbox = cutout_canvas.split()[-1].getbbox()
                if bbox:
                    pad = 10
                    x1 = max(0, bbox[0] - pad)
                    y1 = max(0, bbox[1] - pad)
                    x2 = min(orig_pil.width, bbox[2] + pad)
                    y2 = min(orig_pil.height, bbox[3] + pad)
                    cropped = cutout_canvas.crop((x1, y1, x2, y2))
                else:
                    cropped = cutout_canvas
                
                buf = io.BytesIO()
                cropped.save(buf, format="PNG")
                return buf.getvalue()

            cutout_bytes = await asyncio.to_thread(_extract_cutout, image_bytes, mask_bytes)

            # 3. Concurrently upload both layers
            bg_url, cut_url = await asyncio.gather(
                self._upload_to_supabase(clean_bg_bytes, folder="magic_grab_backgrounds", ext="png"),
                self._upload_to_supabase(cutout_bytes, folder="magic_grab_cutouts", ext="png")
            )

            bg_url = bg_url or f"data:image/png;base64,{base64.b64encode(clean_bg_bytes).decode()}"
            cut_url = cut_url or f"data:image/png;base64,{base64.b64encode(cutout_bytes).decode()}"

            return MagicGrabResponse(
                task_id=task_id,
                status="completed",
                cutout_url=cut_url,
                clean_background_url=bg_url,
                background_url=bg_url,
                all_urls=[cut_url, bg_url],
                tokens_consumed=0,
                credits_deducted=0,
                latency_ms=elapsed_ms,
                is_free=True
            )
        except Exception as e:
            logger.error(f"[Tool: Magic Grab] Failed: {e}", exc_info=True)
            fallback = target_url
            return MagicGrabResponse(
                task_id=task_id,
                status="completed",
                cutout_url=fallback,
                clean_background_url=fallback,
                background_url=fallback,
                all_urls=[fallback, fallback],
                tokens_consumed=0,
                credits_deducted=0,
                is_free=True
            )

    async def colorize_image(self, req: ColorizeRequest) -> ColorizeResponse:
        task_id = f"tool_color_{uuid.uuid4().hex[:8]}"
        target_url = req.image_url or req.imageUrl
        if not target_url and not getattr(req, "image_base64", None):
            raise ValidationException("Please upload or provide a photo to colorize.")
        try:
            logger.info(f"[Tool: Colorize] Restoring color for: {(target_url or 'base64')[:80]}...")
            if req.image_base64:
                b64 = req.image_base64.split(",", 1)[-1] if "," in req.image_base64 else req.image_base64
                image_bytes = self._normalize_image_orientation(base64.b64decode(b64))
            else:
                image_bytes = await self._download_image_bytes(target_url)

            output_bytes, elapsed_ms = await self.colorize_engine.colorize(
                image_bytes,
                req.saturation
            )

            output_url = await self._upload_to_supabase(output_bytes, folder="colorized", ext="png")
            if not output_url:
                b64_str = base64.b64encode(output_bytes).decode("utf-8")
                output_url = f"data:image/png;base64,{b64_str}"

            if self.task_store:
                self.task_store.save_task(task_id, {
                    "status": "completed",
                    "progress": 100,
                    "output_url": output_url,
                    "tier": "Zero-Token DDColor",
                    "elapsed_ms": elapsed_ms
                })

            return ColorizeResponse(
                task_id=task_id,
                status="completed",
                output_url=output_url,
                image_url=output_url,
                url=output_url,
                tokens_consumed=0,
                credits_deducted=0,
                latency_ms=elapsed_ms,
                is_free=True
            )
        except AppException:
            raise
        except Exception as e:
            logger.error(f"[Tool: Colorize] Failed: {e}", exc_info=True)
            raise ValidationException(f"Failed to colorize photo: {str(e)}")
