import time
import uuid
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, Depends, Query, UploadFile, File as FastAPIFile, HTTPException, Body
from app.api.deps import get_vision_service, get_storage_provider
from app.core.auth import get_current_user
from app.infrastructure.storage.storage_provider import IStorageProvider
from app.services.vision_service import VisionService
from app.schemas.vision import VisionScanRequest, VisionScanResponse
from app.core.supabase_client import get_supabase_admin
from app.services.privacy_service import PrivacyService
from app.core.logging import logger

router = APIRouter(tags=["Vision Scanner"])
_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB hard ceiling
_MAX_REF_DIM = 1280  # Max width/height for reference uploads (saves 95%+ storage)
_LAST_TTL_CLEANUP_TS = 0.0

@router.post("/vision-scan", response_model=VisionScanResponse)
async def scan_reference_photo(
    payload: Optional[VisionScanRequest] = Body(None),
    photo_url: Optional[str] = Query(None, description="Public image URL or reference key to scan"),
    current_user: dict = Depends(get_current_user),
    service: VisionService = Depends(get_vision_service)
):
    """
    Scans a reference photo aesthetics and camera optics.
    Accepts photo_url from either JSON request body or URL query parameter.
    """
    target_url = None
    if payload:
        target_url = payload.photo_url or payload.image_url
    if not target_url:
        target_url = photo_url

    if not target_url or not target_url.strip():
        raise HTTPException(
            status_code=422,
            detail="Either photo_url or image_url must be provided in the request body or query parameter."
        )

    return await service.scan_photo(target_url.strip())

@router.post("/upload-reference")
async def upload_reference_photo(
    background_tasks: BackgroundTasks,
    file: UploadFile = FastAPIFile(...),
    current_user: dict = Depends(get_current_user),
    storage: IStorageProvider = Depends(get_storage_provider)
):
    global _LAST_TTL_CLEANUP_TS
    try:
        ext = file.filename.split(".")[-1].lower() if file.filename and "." in file.filename else "png"
        content_type = file.content_type or ("image/png" if ext == "png" else "image/jpeg")
        content = await file.read(_MAX_UPLOAD_BYTES + 1)

        if not content or len(content) == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty (0 bytes). Please select a valid photo.")
        if len(content) > _MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Uploaded file exceeds 10 MB limit. Please select a smaller photo.")

        try:
            import io
            import numpy as np
            from PIL import Image, ImageOps
            pil_img = Image.open(io.BytesIO(content))
            pil_img.verify()
            # Re-open, normalize EXIF orientation, check contrast, and downscale/compress
            img = ImageOps.exif_transpose(Image.open(io.BytesIO(content))).convert("RGB")
            if np.std(np.array(img.convert("L"))) < 2.0:
                raise HTTPException(
                    status_code=400,
                    detail="The uploaded photo is completely blank or uniform white. Please upload a clear photo with visible content."
                )
            if max(img.size) > _MAX_REF_DIM:
                img.thumbnail((_MAX_REF_DIM, _MAX_REF_DIM), Image.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            img.save(out_buf, format="JPEG", quality=85, optimize=True)
            content = out_buf.getvalue()
            ext = "jpg"
            content_type = "image/jpeg"
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                status_code=400,
                detail="The uploaded file is corrupted or not a valid image format (JPG, PNG, HEIC)."
            )

        now_ts = time.time()
        if now_ts - _LAST_TTL_CLEANUP_TS > 600:
            _LAST_TTL_CLEANUP_TS = now_ts
            background_tasks.add_task(PrivacyService.cleanup_old_references, 30)

        public_url = await storage.upload(
            data=content,
            folder="reference-images",
            file_prefix="ref",
            ext=ext,
            content_type=content_type
        )
        if not public_url:
            import base64
            b64 = base64.b64encode(content).decode("utf-8")
            public_url = f"data:{content_type};base64,{b64}"

        return {"url": public_url, "file_path": public_url}
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"[Storage] Reference upload notice: {e}. Falling back to Data URI.")
        try:
            import base64
            file.file.seek(0)
            content = await file.read()
            ext = file.filename.split(".")[-1].lower() if file.filename and "." in file.filename else "png"
            content_type = file.content_type or ("image/png" if ext == "png" else "image/jpeg")
            b64 = base64.b64encode(content).decode("utf-8")
            return {"url": f"data:{content_type};base64,{b64}", "file_path": ""}
        except Exception as e2:
            logger.error(f"[Storage] Reference fallback failed: {e2}")
            raise HTTPException(status_code=500, detail=f"Storage upload failed: {str(e)}")

@router.post("/cleanup-reference")
async def cleanup_reference_photo(
    payload: dict = Body(...),
    current_user: dict = Depends(get_current_user)
):
    """Zero-Retention endpoint: Explicitly deletes an ephemeral reference photo."""
    user_id = current_user.get("user_id")
    if not user_id or user_id in ("undefined", "null", "guest"):
        raise HTTPException(status_code=401, detail="Authentication required.")

    url_or_path = (
        payload.get("url")
        or payload.get("path")
        or payload.get("file_path")
        or payload.get("image_url")
    )
    if not url_or_path or not isinstance(url_or_path, str):
        return {"status": "noop"}
    if ".." in url_or_path or "reference-images/" not in url_or_path:
        raise HTTPException(status_code=403, detail="Only ephemeral reference-images assets can be purged.")
    await PrivacyService.purge_reference_images([url_or_path], delay_seconds=0)
    return {"status": "purged", "target": url_or_path}
