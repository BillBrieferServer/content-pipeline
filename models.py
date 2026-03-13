"""Pydantic models for CES Content Pipeline."""
from pydantic import BaseModel
from typing import Optional
from datetime import datetime


class RawItem(BaseModel):
    id: Optional[int] = None
    source_id: int
    fingerprint: str
    external_url: Optional[str] = None
    title: Optional[str] = None
    raw_text: Optional[str] = None
    published_at: Optional[datetime] = None


class ProcessedItem(BaseModel):
    id: Optional[int] = None
    raw_item_id: int
    relevance_score: float
    categories: list[str]
    summary: str
    key_facts: Optional[dict] = None
    suggested_angle: Optional[str] = None
    tone: str


class ContentPiece(BaseModel):
    id: Optional[int] = None
    processed_item_id: int
    content_type: str
    headline: str
    hook: str
    body: str
    target_audience: Optional[str] = "general"
    image_path: Optional[str] = None
    image_prompt: Optional[str] = None
