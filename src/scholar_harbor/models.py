from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class SearchRequest(BaseModel):
    query: str = Field(min_length=3, max_length=4000)
    limit: Literal[300, 1000, 3000] = 1000
    year_from: int | None = Field(default=None, ge=1500, le=2100)
    year_to: int | None = Field(default=None, ge=1500, le=2100)
    work_types: list[str] = Field(
        default_factory=lambda: ["article", "dissertation", "preprint"]
    )
    use_ai_rerank: bool = True

    @field_validator("query")
    @classmethod
    def normalize_query(cls, value: str) -> str:
        return " ".join(value.split())


class SearchIntent(BaseModel):
    english_query: str
    alternate_queries: list[str] = Field(default_factory=list)
    include_terms: list[str] = Field(default_factory=list)
    exclude_terms: list[str] = Field(default_factory=list)
    explanation: str = ""


class Paper(BaseModel):
    id: str
    title: str
    abstract: str = ""
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    work_type: str = "other"
    venue: str = ""
    doi: str = ""
    url: str = ""
    pdf_url: str = ""
    pdf_urls: list[str] = Field(default_factory=list)
    oa_status: str = "unknown"
    cited_by_count: int = 0
    source_id: str = ""
    source_type: str = ""
    source_metrics: dict[str, float] = Field(default_factory=dict)
    source_queries: list[str] = Field(default_factory=list)
    topic_score: float = 0
    source_quality_score: float = 0
    citation_score: float = 0
    relevance_score: float = 0
    relevance_reason: str = ""
    zotero_status: str = "unchecked"
    raw: dict[str, Any] = Field(default_factory=dict, exclude=True)


class SearchResponse(BaseModel):
    search_id: str
    intent: SearchIntent
    total_found: int
    returned: int
    papers: list[Paper]
    warnings: list[str] = Field(default_factory=list)


class DownloadRequest(BaseModel):
    search_id: str
    paper_ids: list[str] = Field(min_length=1, max_length=25)


class JobResponse(BaseModel):
    job_id: str
    status: str
