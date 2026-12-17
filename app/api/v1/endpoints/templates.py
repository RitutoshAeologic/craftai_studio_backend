import hashlib
import json
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.core.logging import logger
from app.core.supabase_client import get_supabase_admin
from app.schemas.templates import TemplateChoiceItem, TemplateItem, TemplateListResponse

router = APIRouter(tags=["Templates & Catalog"])

_CACHE_HEADERS = {
    "Cache-Control": "public, max-age=300, stale-while-revalidate=600",
}

_PUBLIC_TEMPLATE_COLUMNS = (
    "id,slug,app_mode,category_id,category_slug,title,tagline,cta_label,"
    "preview_image_url,preview_video_url,reference_image_url,sample_people_urls,"
    "render_mode,default_overlay_text,max_photos,face_lock,credit_cost,choices,"
    "religion_tags,language_codes,is_trending,sort_order,min_app_version,updated_at"
)


def _compute_etag(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f'"{hashlib.sha256(raw).hexdigest()[:16]}"'


@router.get("/templates", response_model=TemplateListResponse)
async def list_templates(
    request: Request,
    response: Response,
    mode: str = Query("basic", pattern="^(basic|pro)$"),
    category: Optional[str] = Query(None, max_length=64),
    religion: Optional[str] = Query(None, max_length=128),
    lang: Optional[str] = Query(None, max_length=12),
    q: Optional[str] = Query(None, max_length=120),
    cursor_sort: Optional[int] = Query(None, ge=0),
    cursor_id: Optional[str] = Query(None, max_length=64),
    limit: int = Query(20, ge=1, le=50),
):
    """
    Returns active public templates from `v_public_templates` (DRM safe: omits
    `scene_prompt` and `choices[*].prompt`), with keyset pagination & ETag caching.
    """
    items: List[TemplateItem] = []
    try:
        admin = get_supabase_admin()
        query = (
            admin.table("v_public_templates")
            .select(_PUBLIC_TEMPLATE_COLUMNS)
            .eq("app_mode", mode)
        )
        if category and category.lower() not in ("all", "ai-trending"):
            query = query.eq("category_slug", category.lower())
        if religion and religion.lower() != "all":
            rels = [r.strip().lower() for r in religion.split(",") if r.strip() and r.strip().lower() != "all"]
            if rels:
                query = query.overlaps("religion_tags", [*rels, "all"])
        if lang and lang.lower() != "all":
            query = query.overlaps("language_codes", [lang.lower(), "all"])
        if q and q.strip():
            query = query.ilike("title", f"%{q.strip()}%")
        if cursor_sort is not None and cursor_id:
            try:
                uuid.UUID(cursor_id)
            except ValueError:
                raise HTTPException(status_code=422, detail="Invalid cursor_id UUID.")
            query = query.or_(
                f"sort_order.gt.{cursor_sort},and(sort_order.eq.{cursor_sort},id.gt.{cursor_id})"
            )

        res = query.order("sort_order").order("id").limit(limit).execute()
        for r in res.data or []:
            raw_choices = r.get("choices") or []
            parsed_choices = [
                TemplateChoiceItem(
                    id=str(c.get("id", "")),
                    label=str(c.get("label", "")),
                    thumb_url=c.get("thumb_url"),
                )
                for c in raw_choices
                if isinstance(c, dict)
            ]
            items.append(
                TemplateItem(
                    id=str(r.get("id")),
                    slug=str(r.get("slug", "")),
                    app_mode=str(r.get("app_mode", mode)),
                    category_id=str(r["category_id"]) if r.get("category_id") else None,
                    category_slug=str(r.get("category_slug", "ai-trending")),
                    title=str(r.get("title", "")),
                    tagline=r.get("tagline"),
                    cta_label=str(r.get("cta_label") or "Create"),
                    preview_image_url=str(r.get("preview_image_url") or ""),
                    preview_video_url=r.get("preview_video_url"),
                    reference_image_url=r.get("reference_image_url"),
                    sample_people_urls=r.get("sample_people_urls") or [],
                    render_mode=str(r.get("render_mode") or "ai_generate"),
                    default_overlay_text=r.get("default_overlay_text"),
                    max_photos=int(r.get("max_photos") or 1),
                    face_lock=bool(r.get("face_lock", False)),
                    credit_cost=float(r.get("credit_cost") or 0.0),
                    choices=parsed_choices,
                    religion_tags=r.get("religion_tags") or ["all"],
                    language_codes=r.get("language_codes") or ["all"],
                    is_trending=bool(r.get("is_trending", False)),
                    sort_order=int(r.get("sort_order") or 0),
                    min_app_version=str(r.get("min_app_version") or "1.0.0"),
                    updated_at=str(r["updated_at"]) if r.get("updated_at") else None,
                )
            )
    except Exception as e:
        logger.warning(f"[Templates] Failed to fetch templates: {e}")

    next_sort = items[-1].sort_order if len(items) == limit else None
    next_id = items[-1].id if len(items) == limit else None
    payload = TemplateListResponse(
        templates=items,
        total=len(items),
        next_cursor_sort=next_sort,
        next_cursor_id=next_id,
    )
    etag = _compute_etag(payload.model_dump())
    for k, v in _CACHE_HEADERS.items():
        response.headers[k] = v
    response.headers["ETag"] = etag

    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={**_CACHE_HEADERS, "ETag": etag})

    return payload
