import asyncio
import os
import time
import uuid
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from app.core.config import settings
from app.core.exceptions import AppException
from app.core.logging import get_request_id, logger, reset_request_id, set_request_id
from app.api.v1.router import api_v1_router
from app.services.usage_tracker import HEAVY_ML_PATH_MARKERS, usage_tracker

_ML_SEMAPHORE = asyncio.Semaphore(max(1, int(os.getenv("MAX_CONCURRENT_ML_JOBS", "4"))))
_ML_WAIT_TIMEOUT_S = float(os.getenv("ML_QUEUE_TIMEOUT_SECONDS", "15.0"))

_DEFAULT_AES_KEY = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
_IS_PRODUCTION = getattr(settings, "ENVIRONMENT", "development").strip().lower() == "production"

if _IS_PRODUCTION and getattr(settings, "AES_SECRET_KEY", "") == _DEFAULT_AES_KEY:
    raise RuntimeError("AES_SECRET_KEY must be overridden with a secure 64-hex key in production.")

app = FastAPI(
    title=settings.PROJECT_NAME,
    version="1.0.0",
    description="CraftAI Studio — FastAPI Enterprise Generative AI Gateway"
)

# CORS Configuration: strictly allowlisted origins in production; permissive in local dev/test
_raw_origins = (getattr(settings, "ALLOWED_ORIGINS", "") or "").strip()
_parsed_origins = [o.strip() for o in _raw_origins.split(",") if o.strip()]

if _IS_PRODUCTION:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_parsed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
else:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_origin_regex=r".*",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


@app.middleware("http")
async def free_tier_usage_middleware(request: Request, call_next):
    req_id = (request.headers.get("X-Request-ID") or "").strip()[:32] or uuid.uuid4().hex[:12]
    req_token = set_request_id(req_id)
    start = time.perf_counter()
    is_heavy_ml = request.method != "OPTIONS" and any(
        m in request.url.path.lower() for m in HEAVY_ML_PATH_MARKERS
    )
    acquired = False
    try:
        if is_heavy_ml:
            try:
                await asyncio.wait_for(_ML_SEMAPHORE.acquire(), timeout=_ML_WAIT_TIMEOUT_S)
                acquired = True
            except asyncio.TimeoutError:
                logger.warning(f"[ML_GUARD] Backpressure 503 on {request.url.path}: ML slots full")
                return JSONResponse(
                    status_code=503,
                    headers={"Retry-After": "5", "X-Request-ID": req_id},
                    content={
                        "error": "ServiceBusy",
                        "message": "AI image processing is currently busy. Please retry in a few seconds.",
                        "request_id": req_id,
                    },
                )
        try:
            response = await call_next(request)
        finally:
            if acquired:
                _ML_SEMAPHORE.release()

        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        try:
            resp_bytes = int(response.headers.get("content-length") or 0)
        except ValueError:
            resp_bytes = 0
        stats = usage_tracker.record_request(request.url.path, resp_bytes, latency_ms)
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Request-Latency-Ms"] = str(latency_ms)
        response.headers["X-Response-Bytes"] = str(resp_bytes)
        response.headers["X-FreeTier-Egress-Pct"] = str(stats["egress_pct"])
        if response.status_code >= 500:
            logger.error(f"{request.method} {request.url.path} -> {response.status_code} ({latency_ms}ms)")
        elif response.status_code >= 400 and request.url.path != "/health":
            logger.warning(f"{request.method} {request.url.path} -> {response.status_code} ({latency_ms}ms)")
        elif latency_ms >= 1000.0:
            logger.info(f"[SLOW_REQ] {request.method} {request.url.path} -> {response.status_code} ({latency_ms}ms)")
        return response
    finally:
        reset_request_id(req_token)

# Enterprise Global Exception Handlers
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = exc.errors()
    first_err = errors[0] if errors else {}
    loc = " -> ".join([str(l) for l in first_err.get("loc", [])])
    msg = first_err.get("msg", "Validation error")
    clean_msg = f"Invalid field '{loc}': {msg}" if loc else msg
    logger.warning(f"Validation error on {request.url.path}: {clean_msg}")
    return JSONResponse(
        status_code=422,
        content={
            "error": "ValidationError",
            "message": clean_msg,
            "detail": errors,
            "details": errors
        }
    )

@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    logger.warning(f"HTTPException {exc.status_code} on {request.url.path}: {exc.detail}")
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": "HTTPException",
            "message": str(exc.detail),
            "detail": exc.detail
        }
    )

@app.exception_handler(AppException)
async def app_exception_handler(request: Request, exc: AppException):
    logger.warning(f"Handled AppException on {request.url.path}: {exc.message} (status {exc.status_code})")
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": exc.__class__.__name__,
            "message": exc.message,
            "details": exc.details
        }
    )

@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    req_id = get_request_id()
    logger.critical(f"Unhandled Exception on {request.url.path}: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        headers={"X-Request-ID": req_id},
        content={
            "error": "InternalServerError",
            "message": "An unexpected server error occurred. Our engineering team has been notified.",
            "request_id": req_id,
        }
    )

# Master API v1 Router Registration
app.include_router(api_v1_router, prefix="/api/v1")
app.include_router(api_v1_router, prefix="")  # Support root prefix calls from clients
if not _IS_PRODUCTION:
    app.include_router(api_v1_router, prefix="/api/v1/api/v1")  # Dev-only alias for legacy double-prefix clients

@app.get("/health", tags=["Health"])
def health_check():
    return {
        "status": "healthy",
        "service": settings.PROJECT_NAME,
        "environment": settings.ENVIRONMENT,
        "database": "Supabase PostgreSQL"
    }

from pathlib import Path
from fastapi.responses import FileResponse
from fastapi import HTTPException

@app.get("/api/v1/media/{filename}", tags=["Media"])
async def get_local_media(filename: str):
    """Serves locally rendered images for dev mode and offline storage fallback."""
    clean_name = Path(filename).name
    file_path = Path(__file__).resolve().parent.parent / "storage" / "generations" / clean_name
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail=f"Media file '{clean_name}' not found.")
    return FileResponse(file_path, media_type="image/png")

@app.get("/api/v1/meta", tags=["Metadata"])
def api_metadata():
    return {
        "platform": "CraftAI Studio",
        "architecture": "Enterprise Clean Architecture (Routers -> DTOs -> Domain Services -> Infrastructure Clients)",
        "models_supported": ["flux_schnell", "sdxl", "instantid", "liveportrait"],
        "download_policy": "Flat 2 Credits Idempotent",
        "signed_url_ttl_seconds": 900
    }
