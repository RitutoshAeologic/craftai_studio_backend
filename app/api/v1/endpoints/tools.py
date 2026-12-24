import asyncio
import os
import subprocess
import tempfile
from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from typing import Optional, List, Any
from app.api.deps import get_tool_service
from app.core.auth import get_current_user
from app.services.tool_service import ToolService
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
from app.core.supabase_client import get_supabase_admin
from app.core.logging import logger

router = APIRouter(tags=["Zero-Token Tools"])

def _bind_user(req, current_user: dict):
    """Server-authoritatively bind req.user_id from verified JWT, ignoring client-supplied user_id."""
    uid = str(current_user.get("user_id") or current_user.get("id") or "")
    if hasattr(req, "user_id"):
        req.user_id = uid
    return req


@router.post("/tools/edit-preset", response_model=ToolPresetResponse)
async def tool_edit_preset(
    req: ToolPresetRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """1-Click zero-token preset tool execution with strict subject lock."""
    return await service.execute_preset_tool(_bind_user(req, current_user))

@router.post("/tools/remove-background", response_model=RemoveBackgroundResponse)
async def tool_remove_background(
    req: RemoveBackgroundRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """Zero-Token local CPU background removal (transparent PNG output, zero API cost)."""
    return await service.remove_background(_bind_user(req, current_user))

@router.post("/tools/upscale", response_model=UpscaleResponse)
async def tool_upscale(
    req: UpscaleRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """
    Sub-second Super-Resolution Detail Upscaler (2X HD / 4X Ultra 4K).
    Zero-Token, sub-second execution, preserving micro-textures & aspect ratio.
    """
    return await service.upscale_image(_bind_user(req, current_user))

@router.post("/tools/ai-background", response_model=AiBackgroundResponse)
async def tool_ai_background(
    req: AiBackgroundRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """Pure white e-commerce cutout or smart studio background synthesis."""
    return await service.execute_ai_background(_bind_user(req, current_user))


@router.get("/tools/ai-background/templates")
async def get_ai_background_templates():
    """Returns available AI background backdrop presets with metadata & credit costs."""
    return {
        "status": "success",
        "templates": [
            {
                "id": "pure_white",
                "title": "Pure white",
                "subtitle": "Commercial Cyclo",
                "icon": "⚪",
                "mode": "pure_white",
                "backdrop": "",
                "is_free": True,
                "credits": 0
            },
            {
                "id": "smart",
                "title": "Smart Studio",
                "subtitle": "Product Keylight",
                "icon": "🏢",
                "mode": "smart",
                "backdrop": "commercial photorealistic studio keylight",
                "is_free": False,
                "credits": 10
            },
            {
                "id": "marble",
                "title": "Luxury Marble",
                "subtitle": "Studio Pedestal",
                "icon": "🏛️",
                "mode": "marble",
                "backdrop": "luxury marble pedestal overhead soft spotlight",
                "is_free": False,
                "credits": 10
            },
            {
                "id": "wood",
                "title": "Warm Wood",
                "subtitle": "Cozy Cafe Table",
                "icon": "🪵",
                "mode": "wood",
                "backdrop": "warm wooden tabletop cafe ambient lighting",
                "is_free": False,
                "credits": 10
            },
            {
                "id": "neon",
                "title": "Cyber Neon",
                "subtitle": "Futuristic Glow",
                "icon": "🌆",
                "mode": "neon",
                "backdrop": "cyberpunk neon city illumination reflections",
                "is_free": False,
                "credits": 10
            },
            {
                "id": "custom",
                "title": "Custom Backdrop",
                "subtitle": "Write Any Prompt",
                "icon": "✍️",
                "mode": "custom",
                "backdrop": "",
                "is_free": False,
                "credits": 10
            }
        ]
    }


@router.post("/tools/ai-expand", response_model=AiExpandResponse)
async def tool_ai_expand(
    req: AiExpandRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """Generative canvas outpainting and aspect ratio extension."""
    return await service.execute_ai_expand(_bind_user(req, current_user))

@router.post("/tools/product-detail", response_model=ProductDetailResponse)
async def tool_product_detail(
    req: ProductDetailRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """E-commerce product isolation on luxury studio pedestal."""
    return await service.execute_product_detail(_bind_user(req, current_user))

@router.post("/tools/product-pack", response_model=ProductPackResponse)
async def tool_product_pack(
    req: ProductDetailRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """
    E-Commerce 4-Pack Auto-Listing Generator (Shopify Magic / Photoroom Pro parity).
    1-Tap converts 1 product photo into 4 commercial marketplace listing formats.
    """
    return await service.execute_product_pack(_bind_user(req, current_user))

@router.post("/tools/marketing-poster", response_model=MarketingPosterResponse)
async def tool_marketing_poster(
    req: MarketingPosterRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """Commercial marketing promotional poster layout engine."""
    return await service.generate_marketing_poster(_bind_user(req, current_user))


@router.post("/tools/remove-object", response_model=RemoveObjectResponse)
async def tool_remove_object(
    req: RemoveObjectRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """
    Magic Object Eraser (LaMa Neural Inpainting).
    Erase unwanted people, wires, text, or objects seamlessly in sub-second.
    """
    return await service.remove_object(_bind_user(req, current_user))

@router.post("/tools/magic-grab", response_model=MagicGrabResponse)
async def tool_magic_grab(
    req: MagicGrabRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """
    Canva Magic Grab & Pixel Magic Editor Parity:
    Lifts selected object into a moveable cutout and infills background with LaMa.
    """
    return await service.execute_magic_grab(_bind_user(req, current_user))

@router.post("/tools/colorize", response_model=ColorizeResponse)
async def tool_colorize(
    req: ColorizeRequest,
    current_user: dict = Depends(get_current_user),
    service: ToolService = Depends(get_tool_service)
):
    """
    DDColor High-Fidelity Colorizer.
    Restores natural vibrant color to vintage or B&W photos, preserving 100% native resolution.
    """
    return await service.colorize_image(_bind_user(req, current_user))

@router.get("/tools/history")
async def tool_history(
    user_id: Optional[str] = Query(None),
    tool_type: Optional[str] = Query(None),
    limit: int = Query(20),
    offset: int = Query(0),
    current_user: dict = Depends(get_current_user),
):
    """Retrieves tool generation history for the authenticated user."""
    try:
        admin = get_supabase_admin()
        auth_uid = current_user.get("user_id")
        effective_uid = user_id if (current_user.get("is_dev") and user_id) else auth_uid
        query = admin.from_("jobs").select("*").order("created_at", desc=True).limit(limit).offset(offset)
        if effective_uid and effective_uid not in ("undefined", "null", "default", "guest"):
            query = query.eq("user_id", effective_uid)
        if tool_type and tool_type not in ("all", "ALL", ""):
            query = query.eq("tool_applied", tool_type)
        res = query.execute()
        return res.data or []
    except Exception as e:
        logger.warning(f"[Tool: History] Could not load tool history: {e}")
        return []


_COMPOSE_VIDEO_SEMAPHORE = asyncio.Semaphore(2)


@router.post("/tools/compose-video")
async def compose_video_overlay(
    video: UploadFile = File(...),
    overlay: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """Composites a transparent PNG overlay (photo + text layers) onto an MP4 video via ffmpeg."""
    video_bytes = await video.read()
    overlay_bytes = await overlay.read()
    if not video_bytes or not overlay_bytes:
        raise HTTPException(status_code=400, detail="Both video and overlay files are required.")

    def _run_ffmpeg() -> bytes:
        with tempfile.TemporaryDirectory() as tmp:
            v_path = os.path.join(tmp, "input.mp4")
            o_path = os.path.join(tmp, "overlay.png")
            out_path = os.path.join(tmp, "output.mp4")
            with open(v_path, "wb") as f:
                f.write(video_bytes)
            with open(o_path, "wb") as f:
                f.write(overlay_bytes)

            cmd = [
                "ffmpeg",
                "-y",
                "-i",
                v_path,
                "-i",
                o_path,
                "-filter_complex",
                "[1:v][0:v]scale2ref[ovr][base];[base][ovr]overlay=0:0:format=auto",
                "-c:v",
                "libx264",
                "-profile:v",
                "main",
                "-level",
                "4.0",
                "-preset",
                "veryfast",
                "-threads",
                "2",
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                out_path,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if proc.returncode != 0 or not os.path.exists(out_path):
                raise RuntimeError(proc.stderr[-300:] if proc.stderr else "ffmpeg failed")
            with open(out_path, "rb") as f:
                return f.read()

    try:
        async with _COMPOSE_VIDEO_SEMAPHORE:
            out_bytes = await asyncio.to_thread(_run_ffmpeg)
        return Response(content=out_bytes, media_type="video/mp4")
    except Exception as e:
        logger.error(f"[Tool: ComposeVideo] ffmpeg failed: {e}")
        raise HTTPException(status_code=500, detail="Video composition failed.")
