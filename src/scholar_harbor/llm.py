from __future__ import annotations

import json
import re
import asyncio
from typing import Any

import httpx

from .config import Settings
from .models import Paper, SearchIntent


def _json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    return json.loads(text)


class DeepSeekClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    @property
    def configured(self) -> bool:
        return bool(self.settings.deepseek_api_key)

    async def _chat(self, messages: list[dict[str, str]], max_tokens: int = 3000) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.settings.deepseek_api_key}"}
        payload = {
            "model": self.settings.deepseek_model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "temperature": 0.1,
            "max_tokens": max_tokens,
        }
        async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
            response = await client.post(
                f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions",
                headers=headers,
                json=payload,
            )
            response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        return _json_object(content)

    async def parse_intent(self, query: str) -> SearchIntent:
        if not self.configured:
            return SearchIntent(
                english_query=query,
                alternate_queries=[],
                explanation="未配置 DeepSeek，直接使用原始描述检索。",
            )
        prompt = """You translate a user's literature need into broad but precise English scholarly searches.
Return JSON only with keys: english_query (one concise search phrase), alternate_queries (2 complementary phrases), include_terms (important English terms), exclude_terms (English terms), explanation (brief Chinese explanation).
Do not invent papers, DOI values, authors, or date constraints. Preserve the scientific meaning. Avoid Boolean punctuation that a full-text API may interpret poorly."""
        data = await self._chat(
            [{"role": "system", "content": prompt}, {"role": "user", "content": query}],
            max_tokens=1200,
        )
        return SearchIntent.model_validate(data)

    async def rerank(self, query: str, papers: list[Paper]) -> dict[str, tuple[float, str]]:
        if not self.configured or not papers:
            return {}
        batches = [papers[index : index + 40] for index in range(0, min(len(papers), 200), 40)]
        results = await asyncio.gather(
            *(self._rerank_batch(query, batch) for batch in batches),
            return_exceptions=True,
        )
        output: dict[str, tuple[float, str]] = {}
        errors: list[str] = []
        for result in results:
            if isinstance(result, Exception):
                errors.append(str(result))
            else:
                output.update(result)
        if not output and errors:
            raise RuntimeError(errors[0])
        return output

    async def _rerank_batch(self, query: str, papers: list[Paper]) -> dict[str, tuple[float, str]]:
        compact = [
            {
                "id": paper.id,
                "title": paper.title,
                "year": paper.year,
                "type": paper.work_type,
                "abstract": paper.abstract[:700],
            }
            for paper in papers
        ]
        prompt = """Strictly rank real candidate papers against the user's literature need.
Return JSON only: {"results":[{"id":"exact supplied id","score":0-100,"reason":"one concise Chinese sentence"}]}.
Score scientific relevance, requested method/object and exclusions. Do not reward citation count. Do not add or rename IDs.
Calibration is mandatory: 90-100 only for papers directly demonstrating the requested single-molecule experiment and target discrimination; 75-89 for a closely relevant method; 50-74 for broad reviews or indirect context; below 50 for ensemble-only, generic sensors, or mismatched modalities. At most 10% of a batch may score 90 or above. Use varied scores to create a useful ranking."""
        data = await self._chat(
            [
                {"role": "system", "content": prompt},
                {"role": "user", "content": json.dumps({"need": query, "papers": compact}, ensure_ascii=False)},
            ],
            max_tokens=9000,
        )
        output: dict[str, tuple[float, str]] = {}
        valid_ids = {paper.id for paper in papers}
        for result in data.get("results", []):
            paper_id = str(result.get("id", ""))
            if paper_id in valid_ids:
                output[paper_id] = (
                    max(0.0, min(100.0, float(result.get("score", 0)))),
                    str(result.get("reason", ""))[:240],
                )
        return output
