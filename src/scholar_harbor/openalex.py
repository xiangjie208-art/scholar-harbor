from __future__ import annotations

import asyncio
import math
import re
from email.utils import parsedate_to_datetime
from datetime import UTC, datetime
from typing import Any

import httpx

from .config import Settings
from .models import Paper, SearchIntent, SearchRequest


MAX_API_ATTEMPTS = 4


def retry_delay(response: httpx.Response, attempt: int) -> float:
    """Return a bounded Retry-After or exponential-backoff delay."""
    value = response.headers.get("retry-after", "").strip()
    if value:
        try:
            return min(30.0, max(0.0, float(value)))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=UTC)
                return min(30.0, max(0.0, (retry_at - datetime.now(UTC)).total_seconds()))
            except (TypeError, ValueError, OverflowError):
                pass
    return min(8.0, float(2 ** attempt))


def reconstruct_abstract(index: dict[str, list[int]] | None) -> str:
    if not index:
        return ""
    tokens: list[tuple[int, str]] = []
    for word, positions in index.items():
        tokens.extend((position, word) for position in positions)
    return " ".join(word for _, word in sorted(tokens))


def normalize_doi(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value.strip(), flags=re.I).lower()


def paper_from_work(work: dict[str, Any], source_query: str) -> Paper:
    primary = work.get("primary_location") or {}
    source = primary.get("source") or {}
    best_oa = work.get("best_oa_location") or {}
    pdf_urls: list[str] = []
    for location in [best_oa, *(work.get("locations") or [])]:
        if not isinstance(location, dict):
            continue
        pdf_url = location.get("pdf_url")
        landing_url = location.get("landing_page_url")
        if pdf_url:
            pdf_urls.append(str(pdf_url))
        if landing_url and location.get("is_oa"):
            pdf_urls.append(str(landing_url))
    pdf_urls = list(dict.fromkeys(pdf_urls))
    doi = normalize_doi(work.get("doi"))
    work_id = str(work.get("id", "")).rsplit("/", 1)[-1]
    authors = []
    for authorship in work.get("authorships") or []:
        name = (authorship.get("author") or {}).get("display_name")
        if name:
            authors.append(name)
    work_type = work.get("type") or "other"
    if source.get("type") == "conference" and work_type == "article":
        work_type = "proceedings-article"
    source_id = str(source.get("id") or "").rsplit("/", 1)[-1]
    return Paper(
        id=work_id or doi,
        title=(work.get("display_name") or work.get("title") or "Untitled").strip(),
        abstract=reconstruct_abstract(work.get("abstract_inverted_index")),
        authors=authors,
        year=work.get("publication_year"),
        work_type=work_type,
        venue=source.get("display_name") or "",
        doi=doi,
        url=primary.get("landing_page_url") or (f"https://doi.org/{doi}" if doi else work.get("id", "")),
        pdf_url=best_oa.get("pdf_url") or primary.get("pdf_url") or "",
        pdf_urls=pdf_urls,
        oa_status=(work.get("open_access") or {}).get("oa_status") or "closed",
        cited_by_count=int(work.get("cited_by_count") or 0),
        source_id=source_id,
        source_type=source.get("type") or "",
        source_queries=[source_query],
        relevance_score=float(work.get("relevance_score") or 0),
        raw=work,
    )


class OpenAlexClient:
    base_url = "https://api.openalex.org/works"
    sources_url = "https://api.openalex.org/sources"

    def __init__(self, settings: Settings):
        self.settings = settings

    def _headers(self) -> dict[str, str]:
        user_agent = "ScholarHarbor/0.1"
        if self.settings.contact_email:
            user_agent += f" (mailto:{self.settings.contact_email})"
        return {"User-Agent": user_agent}

    async def _get(self, client: httpx.AsyncClient, url: str, params: dict[str, Any]) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(MAX_API_ATTEMPTS):
            try:
                response = await client.get(url, params=params)
                if response.status_code not in {429, 500, 502, 503, 504}:
                    response.raise_for_status()
                    return response
                last_error = httpx.HTTPStatusError(
                    f"OpenAlex 返回 HTTP {response.status_code}",
                    request=response.request,
                    response=response,
                )
                if attempt < MAX_API_ATTEMPTS - 1:
                    await asyncio.sleep(retry_delay(response, attempt))
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last_error = exc
                if attempt < MAX_API_ATTEMPTS - 1:
                    await asyncio.sleep(min(8.0, float(2 ** attempt)))
        raise RuntimeError(f"OpenAlex 请求在 {MAX_API_ATTEMPTS} 次尝试后失败：{last_error}")

    async def search(self, request: SearchRequest, intent: SearchIntent) -> tuple[list[Paper], int, list[str]]:
        if not self.settings.openalex_api_key:
            raise RuntimeError("OPENALEX_API_KEY 未配置")
        queries = [intent.english_query, *intent.alternate_queries]
        queries = list(dict.fromkeys(q.strip() for q in queries if q.strip()))[:3]
        allocation = max(100, math.ceil(request.limit / max(1, len(queries))))
        tasks = [self._search_one(q, allocation, request) for q in queries]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        warnings: list[str] = []
        total_found = 0
        merged: dict[str, Paper] = {}
        title_index: dict[str, str] = {}
        for query, result in zip(queries, results, strict=False):
            if isinstance(result, Exception):
                warnings.append(f"检索式“{query}”失败：{result}")
                continue
            works, count = result
            total_found = max(total_found, count)
            for work in works:
                paper = paper_from_work(work, query)
                key = paper.doi or paper.id
                normalized_title = re.sub(r"\W+", "", paper.title.lower())
                if not key and normalized_title:
                    key = title_index.get(normalized_title, normalized_title)
                if key in merged:
                    existing = merged[key]
                    existing.source_queries = list(dict.fromkeys([*existing.source_queries, query]))
                    if not existing.abstract and paper.abstract:
                        existing.abstract = paper.abstract
                    if not existing.pdf_url and paper.pdf_url:
                        existing.pdf_url = paper.pdf_url
                    existing.pdf_urls = list(dict.fromkeys([*existing.pdf_urls, *paper.pdf_urls]))
                else:
                    merged[key] = paper
                    if normalized_title:
                        title_index[normalized_title] = key
        papers = list(merged.values())
        try:
            await self._enrich_source_metrics(papers)
        except Exception as exc:
            warnings.append(f"期刊质量指标获取失败，将仅按主题相关度与文章被引排序：{exc}")
        self._score(papers, intent)
        self.rank(papers)
        return papers[: request.limit], total_found, warnings

    async def _enrich_source_metrics(self, papers: list[Paper]) -> None:
        source_ids = list(dict.fromkeys(p.source_id for p in papers if p.source_id))
        if not source_ids:
            return
        batches = [source_ids[index:index + 100] for index in range(0, len(source_ids), 100)]
        headers = self._headers()

        async def fetch_batch(batch: list[str]) -> list[dict[str, Any]]:
            params = {
                "api_key": self.settings.openalex_api_key,
                "filter": "openalex:" + "|".join(batch),
                "per_page": 100,
                "select": "id,type,summary_stats",
            }
            async with httpx.AsyncClient(timeout=40, trust_env=False, headers=headers) as client:
                response = await self._get(client, self.sources_url, params)
                return response.json().get("results") or []

        results = await asyncio.gather(*(fetch_batch(batch) for batch in batches))
        metrics_by_source: dict[str, dict[str, float]] = {}
        for source in (item for batch in results for item in batch):
            source_id = str(source.get("id") or "").rsplit("/", 1)[-1]
            stats = source.get("summary_stats") or {}
            metrics_by_source[source_id] = {
                "two_year_mean_citedness": float(stats.get("2yr_mean_citedness") or 0),
                "h_index": float(stats.get("h_index") or 0),
                "i10_index": float(stats.get("i10_index") or 0),
            }
        for paper in papers:
            paper.source_metrics = metrics_by_source.get(paper.source_id, {})

    async def _search_one(self, query: str, limit: int, request: SearchRequest) -> tuple[list[dict[str, Any]], int]:
        filters = []
        if request.year_from:
            filters.append(f"from_publication_date:{request.year_from}-01-01")
        if request.year_to:
            filters.append(f"to_publication_date:{request.year_to}-12-31")
        if request.work_types:
            filters.append("type:" + "|".join(request.work_types))
        cursor = "*"
        works: list[dict[str, Any]] = []
        total = 0
        headers = self._headers()
        async with httpx.AsyncClient(timeout=40, trust_env=False, headers=headers) as client:
            while len(works) < limit:
                params = {
                    "api_key": self.settings.openalex_api_key,
                    "search": query,
                    "per_page": min(100, limit - len(works)),
                    "cursor": cursor,
                    "select": "id,doi,display_name,publication_year,type,authorships,primary_location,best_oa_location,locations,open_access,cited_by_count,abstract_inverted_index,relevance_score",
                }
                if filters:
                    params["filter"] = ",".join(filters)
                response = await self._get(client, self.base_url, params)
                payload = response.json()
                total = int(payload.get("meta", {}).get("count") or 0)
                batch = payload.get("results") or []
                works.extend(batch)
                next_cursor = payload.get("meta", {}).get("next_cursor")
                if not batch or not next_cursor:
                    break
                cursor = next_cursor
        return works, total

    @staticmethod
    def _score(papers: list[Paper], intent: SearchIntent) -> None:
        include = [term.lower() for term in intent.include_terms]
        exclude = [term.lower() for term in intent.exclude_terms]
        max_log_relevance = max(
            [math.log1p(max(0.0, float(paper.relevance_score))) for paper in papers] or [1.0]
        )
        for paper in papers:
            haystack = f"{paper.title} {paper.abstract}".lower()
            include_hits = sum(term in haystack for term in include)
            exclude_hits = sum(term in haystack for term in exclude)
            source_bonus = min(10, 4 * len(paper.source_queries))
            citation_bonus = min(8, math.log1p(paper.cited_by_count) * 1.4)
            normalized_relevance = 48 * math.log1p(max(0.0, paper.relevance_score)) / max_log_relevance
            paper.topic_score = round(max(0, min(95, 18 + normalized_relevance + include_hits * 3 - exclude_hits * 12 + source_bonus + citation_bonus)), 1)
            paper.relevance_score = paper.topic_score
            paper.relevance_reason = f"命中 {include_hits} 个核心概念；来自 {len(paper.source_queries)} 个检索式。"

    @staticmethod
    def _percentiles(values: list[float]) -> list[float]:
        if not values:
            return []
        ordered = sorted((value, index) for index, value in enumerate(values))
        result = [0.0] * len(values)
        denominator = max(1, len(values) - 1)
        cursor = 0
        while cursor < len(ordered):
            end = cursor + 1
            while end < len(ordered) and ordered[end][0] == ordered[cursor][0]:
                end += 1
            percentile = 100 * (((cursor + end - 1) / 2) / denominator)
            for _, original_index in ordered[cursor:end]:
                result[original_index] = percentile
            cursor = end
        return result

    @classmethod
    def rank(cls, papers: list[Paper]) -> None:
        """Combine topical fit with transparent OpenAlex source and citation proxies."""
        if not papers:
            return
        current_year = datetime.now(UTC).year
        source_indices = [index for index, paper in enumerate(papers) if paper.source_metrics]
        h_values = [math.log1p(papers[index].source_metrics.get("h_index", 0)) for index in source_indices]
        two_year_values = [math.log1p(papers[index].source_metrics.get("two_year_mean_citedness", 0)) for index in source_indices]
        citation_rates = [
            math.log1p(p.cited_by_count / max(1, current_year - (p.year or current_year) + 1))
            for p in papers
        ]
        h_percentiles = [0.0] * len(papers)
        two_year_percentiles = [0.0] * len(papers)
        for source_index, percentile in zip(source_indices, cls._percentiles(h_values), strict=False):
            h_percentiles[source_index] = percentile
        for source_index, percentile in zip(source_indices, cls._percentiles(two_year_values), strict=False):
            two_year_percentiles[source_index] = percentile
        citation_percentiles = cls._percentiles(citation_rates)

        for index, paper in enumerate(papers):
            has_source_metrics = bool(paper.source_metrics)
            paper.source_quality_score = round(
                0.55 * h_percentiles[index] + 0.45 * two_year_percentiles[index]
                if has_source_metrics else 0,
                1,
            )
            paper.citation_score = round(citation_percentiles[index], 1)
            if paper.work_type == "article" and has_source_metrics:
                overall = 0.55 * paper.topic_score + 0.35 * paper.source_quality_score + 0.10 * paper.citation_score
            elif paper.work_type == "proceedings-article":
                overall = 0.75 * paper.topic_score + 0.15 * paper.source_quality_score + 0.10 * paper.citation_score
            else:
                overall = 0.85 * paper.topic_score + 0.15 * paper.citation_score
            paper.relevance_score = round(max(0, min(100, overall)), 1)
        papers.sort(key=lambda paper: (paper.relevance_score, paper.topic_score), reverse=True)
