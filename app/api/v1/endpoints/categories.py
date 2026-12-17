import hashlib
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query, Request, Response

from app.core.logging import logger
from app.core.supabase_client import get_supabase_admin
from app.schemas.category import CategoryItem, CategoryListResponse

router = APIRouter(tags=["Categories & Taxonomy"])

_CACHE_HEADERS = {
    "Cache-Control": "public, max-age=300, stale-while-revalidate=600",
}

_CATEGORY_COLUMNS = (
    "id,slug,name,description,icon_name,keywords,sort_order,is_active,"
    "app_mode,cover_image_url,religion_tags,language_codes"
)

# Standard starter categories fallback (parity when Supabase is offline/migrating)
_FALLBACK_CATEGORIES: List[Dict[str, Any]] = [
    {
        "id": "11111111-0000-0000-0000-000000000001",
        "slug": "photorealism",
        "name": "Photorealism",
        "description": "High-fidelity photographic portraits, 85mm optics, and lifelike textures",
        "icon_name": "camera_alt",
        "keywords": ["photo", "photograph", "85mm", "portrait", "realistic", "dslr"],
        "sort_order": 1,
        "is_active": True,
        "app_mode": "pro",
        "religion_tags": ["all"],
        "language_codes": ["all"],
    },
    {
        "id": "11111111-0000-0000-0000-000000000002",
        "slug": "anime",
        "name": "Anime",
        "description": "Japanese animation, cel-shaded characters, and vibrant illustrative art",
        "icon_name": "palette",
        "keywords": ["anime", "manga", "ghibli", "makoto shinkai", "cel shaded", "waifu"],
        "sort_order": 2,
        "is_active": True,
        "app_mode": "pro",
        "religion_tags": ["all"],
        "language_codes": ["all"],
    },
    {
        "id": "11111111-0000-0000-0000-000000000003",
        "slug": "cyberpunk",
        "name": "Cyberpunk",
        "description": "Futuristic neon cities, cyborg aesthetics, holographic glow, and synthwave",
        "icon_name": "electric_bolt",
        "keywords": ["cyberpunk", "neon", "futuristic", "cyborg", "synthwave", "sci-fi"],
        "sort_order": 3,
        "is_active": True,
        "app_mode": "pro",
        "religion_tags": ["all"],
        "language_codes": ["all"],
    },
    {
        "id": "11111111-0000-0000-0000-000000000004",
        "slug": "3d-render",
        "name": "3D Render",
        "description": "CGI models, claymation, Octane/Blender renders, and isometric scenes",
        "icon_name": "view_in_ar",
        "keywords": ["3d", "render", "octane", "blender", "unreal engine", "cgi", "pixar"],
        "sort_order": 4,
        "is_active": True,
        "app_mode": "pro",
        "religion_tags": ["all"],
        "language_codes": ["all"],
    },
    {
        "id": "11111111-0000-0000-0000-000000000005",
        "slug": "character",
        "name": "Character",
        "description": "Portraits, warriors, heroes, and unique concept character avatars",
        "icon_name": "person",
        "keywords": ["character", "portrait", "warrior", "knight", "woman", "man", "hero"],
        "sort_order": 5,
        "is_active": True,
        "app_mode": "pro",
        "religion_tags": ["all"],
        "language_codes": ["all"],
    },
    {
        "id": "11111111-0000-0000-0000-000000000006",
        "slug": "architecture",
        "name": "Architecture",
        "description": "Interior design, modern facades, structural blueprints, and landscapes",
        "icon_name": "apartment",
        "keywords": ["architecture", "building", "house", "interior", "facade", "villa"],
        "sort_order": 6,
        "is_active": True,
        "app_mode": "pro",
        "religion_tags": ["all"],
        "language_codes": ["all"],
    },
    {
        "id": "11111111-0000-0000-0000-000000000007",
        "slug": "product",
        "name": "Product",
        "description": "E-commerce packaging, bottle mockups, studio lighting, and consumer goods",
        "icon_name": "inventory_2",
        "keywords": ["product", "mockup", "bottle", "packaging", "watch", "sneakers"],
        "sort_order": 7,
        "is_active": True,
        "app_mode": "pro",
        "religion_tags": ["all"],
        "language_codes": ["all"],
    },
]


def _compute_etag(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f'"{hashlib.sha256(raw).hexdigest()[:16]}"'


@router.get("/categories", response_model=CategoryListResponse)
async def list_categories(
    request: Request,
    response: Response,
    mode: Optional[str] = Query(None, pattern="^(pro|basic|both)$"),
    religion: Optional[str] = Query(None, max_length=128),
    lang: Optional[str] = Query(None, max_length=12),
):
    """Returns active taxonomy categories filtered by mode/religion/language with ETag caching."""
    items: List[CategoryItem] = []
    try:
        admin = get_supabase_admin()
        q = admin.table("categories").select(_CATEGORY_COLUMNS).eq("is_active", True)
        if mode and mode != "both":
            q = q.in_("app_mode", [mode, "both"])
        if religion and religion.lower() != "all":
            rels = [r.strip().lower() for r in religion.split(",") if r.strip() and r.strip().lower() != "all"]
            if rels:
                q = q.overlaps("religion_tags", [*rels, "all"])
        if lang and lang.lower() != "all":
            q = q.overlaps("language_codes", [lang.lower(), "all"])

        res = q.order("sort_order").execute()
        if res.data:
            items = [
                CategoryItem(
                    id=str(r.get("id")),
                    slug=r.get("slug", "general"),
                    name=r.get("name", "General"),
                    description=r.get("description"),
                    icon_name=r.get("icon_name", "auto_awesome"),
                    keywords=r.get("keywords") or [],
                    sort_order=r.get("sort_order", 0),
                    is_active=r.get("is_active", True),
                    app_mode=r.get("app_mode", "pro"),
                    cover_image_url=r.get("cover_image_url"),
                    religion_tags=r.get("religion_tags") or ["all"],
                    language_codes=r.get("language_codes") or ["all"],
                )
                for r in res.data
            ]
    except Exception as e:
        logger.debug(f"[Categories] Supabase query fallback to starter categories: {e}")

    if not items:
        filtered = [
            r
            for r in _FALLBACK_CATEGORIES
            if not mode or mode == "both" or r.get("app_mode") in (mode, "both")
        ]
        items = [CategoryItem(**r) for r in filtered]

    payload = CategoryListResponse(categories=items, total=len(items))
    etag = _compute_etag(payload.model_dump())
    for k, v in _CACHE_HEADERS.items():
        response.headers[k] = v
    response.headers["ETag"] = etag

    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={**_CACHE_HEADERS, "ETag": etag})

    return payload
