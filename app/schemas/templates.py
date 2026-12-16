from typing import List, Optional
from pydantic import BaseModel, Field


class TemplateChoiceItem(BaseModel):
    id: str
    label: str
    thumb_url: Optional[str] = None


class TemplateItem(BaseModel):
    id: str
    slug: str
    app_mode: str = "basic"
    category_id: Optional[str] = None
    category_slug: str = "ai-trending"
    title: str
    tagline: Optional[str] = None
    cta_label: str = "Create"
    preview_image_url: str
    preview_video_url: Optional[str] = None
    reference_image_url: Optional[str] = None
    sample_people_urls: List[str] = Field(default_factory=list)
    render_mode: str = "ai_generate"
    default_overlay_text: Optional[str] = None
    max_photos: int = 1
    face_lock: bool = False
    credit_cost: float = 20.0
    choices: List[TemplateChoiceItem] = Field(default_factory=list)
    religion_tags: List[str] = Field(default_factory=lambda: ["all"])
    language_codes: List[str] = Field(default_factory=lambda: ["all"])
    is_trending: bool = False
    sort_order: int = 0
    min_app_version: str = "1.0.0"
    updated_at: Optional[str] = None


class TemplateListResponse(BaseModel):
    templates: List[TemplateItem]
    total: int
    next_cursor_sort: Optional[int] = None
    next_cursor_id: Optional[str] = None
