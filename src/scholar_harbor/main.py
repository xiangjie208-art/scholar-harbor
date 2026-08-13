from __future__ import annotations

import asyncio
import socket
import uuid
from contextlib import asynccontextmanager
from typing import Any

import httpx
import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, HttpUrl

from .config import settings
from .db import Database
from .downloader import NeedsLoginError, PaperDownloader, respectful_pause
from .llm import DeepSeekClient
from .models import DownloadRequest, JobResponse, Paper, SearchRequest, SearchResponse
from .openalex import OpenAlexClient
from .zotero import ZoteroClient


db = Database(settings.database_path)
llm = DeepSeekClient(settings)
openalex = OpenAlexClient(settings)
downloader = PaperDownloader(settings)
zotero = ZoteroClient(settings)
download_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.ensure_directories()
    db.initialize()
    db.recover_interrupted_jobs()
    yield


app = FastAPI(title="Scholar Harbor API", version="0.1.0-alpha.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:3000", "http://localhost:3000", "http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "services": {
            "openalex": {"configured": bool(settings.openalex_api_key)},
            "deepseek": {"configured": llm.configured, "model": settings.deepseek_model},
            "zotero": {"configured": zotero.configured},
            "pdf_directory": {"configured": True, "path": str(settings.pdf_directory)},
            "campus_direct": {"configured": settings.institutional_access_mode == "direct"},
            "publisher_proxy": {"configured": True, "mode": settings.publisher_browser_proxy_mode},
        },
    }


async def _probe(url: str) -> dict[str, Any]:
    try:
        user_agent = "ScholarHarbor/0.1"
        if settings.contact_email:
            user_agent += f" (mailto:{settings.contact_email})"
        async with httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=True) as client:
            response = await client.get(url, headers={"User-Agent": user_agent})
        return {"ok": response.status_code < 500, "status": response.status_code, "final_url": str(response.url)}
    except Exception as exc:
        return {"ok": False, "message": str(exc)}


@app.get("/api/diagnostics")
async def diagnostics() -> dict[str, Any]:
    openalex_probe, wiley_probe, elsevier_probe, zotero_probe = await asyncio.gather(
        _probe("https://api.openalex.org"),
        _probe("https://doi.org/10.1002/anie.202203830"),
        _probe("https://doi.org/10.1016/j.cej.2026.176434"),
        zotero.status(),
    )
    return {
        "hostname": socket.gethostname(),
        "network_mode": settings.network_mode,
        "institutional_access_mode": settings.institutional_access_mode,
        "openalex": openalex_probe,
        "wiley_test": wiley_probe,
        "elsevier_test": elsevier_probe,
        "zotero": zotero_probe,
    }


@app.post("/api/search", response_model=SearchResponse)
async def search(request: SearchRequest) -> SearchResponse:
    warnings: list[str] = []
    try:
        intent = await llm.parse_intent(request.query)
    except Exception as exc:
        warnings.append(f"DeepSeek 意图解析失败，已回退为原始检索：{exc}")
        from .models import SearchIntent
        intent = SearchIntent(english_query=request.query, explanation="使用原始描述检索。")
    try:
        papers, total_found, search_warnings = await openalex.search(request, intent)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    warnings.extend(search_warnings)
    if request.use_ai_rerank and llm.configured:
        try:
            reranked = await llm.rerank(request.query, papers[:200])
            for paper in papers:
                if paper.id in reranked:
                    ai_score, reason = reranked[paper.id]
                    paper.topic_score = round(ai_score * 0.85 + paper.topic_score * 0.15, 1)
                    paper.relevance_reason = reason
            openalex.rank(papers)
        except Exception as exc:
            warnings.append(f"DeepSeek 精排失败，保留本地排序：{exc}")
    warnings.append("期刊质量分是 OpenAlex 2 年平均被引与 h-index 的候选集百分位代理，不是 Clarivate 影响因子；综合分不按出版社名称加减分。")
    search_id = uuid.uuid4().hex
    db.save_search(search_id, request.query, intent.model_dump(), [paper.model_dump() for paper in papers])
    return SearchResponse(
        search_id=search_id,
        intent=intent,
        total_found=total_found,
        returned=len(papers),
        papers=papers,
        warnings=warnings,
    )


async def _process_download_item(job_id: str, paper: Paper, interactive_browser: bool = False) -> None:
    try:
        if zotero.configured and paper.doi:
            db.update_job_item(
                job_id,
                paper.id,
                "checking_zotero",
                "正在检查 Zotero 是否已有相同 DOI。",
            )
            existing_parent = await zotero.find_by_doi(paper.doi)
            if existing_parent:
                existing_pdf = await zotero.find_pdf_attachment(existing_parent)
                if existing_pdf:
                    db.update_job_item(
                        job_id,
                        paper.id,
                        "complete",
                        f"Zotero 已有 PDF（{existing_pdf['link_mode']}），已跳过重复下载",
                        existing_pdf.get("path", ""),
                        existing_parent,
                    )
                    return
        use_interactive_browser = paper.doi.startswith("10.1021/")
        if use_interactive_browser:
            db.update_job_item(
                job_id,
                paper.id,
                "browser_login",
                "已用普通 Edge 打开 ACS 并自动请求 PDF；程序会监控下载、校验文献并入库。",
            )
        path = await downloader.download(paper, interactive_browser=use_interactive_browser)
        if not zotero.configured:
            raise RuntimeError("PDF 已下载，但 Zotero API 尚未配置")
        parent_key = await zotero.create_or_get_item(paper)
        await zotero.attach_linked_file(parent_key, str(path.resolve()), "PDF（本地链接）")
        db.update_job_item(job_id, paper.id, "complete", "已下载并链接到 Zotero", str(path), parent_key)
    except NeedsLoginError as exc:
        db.update_job_item(job_id, paper.id, "needs_login", str(exc))
    except Exception as exc:
        db.update_job_item(job_id, paper.id, "failed", str(exc))


async def _run_download_job(job_id: str, papers: list[dict[str, Any]]) -> None:
    async with download_lock:
        db.set_job_running(job_id)
        for raw in papers:
            paper = Paper.model_validate(raw)
            await _process_download_item(job_id, paper)
            await respectful_pause(20 if paper.oa_status == "closed" else 2)


async def _run_download_retry(job_id: str, paper: Paper) -> None:
    async with download_lock:
        await _process_download_item(job_id, paper, True)


@app.post("/api/downloads", response_model=JobResponse)
async def create_download(request: DownloadRequest, background_tasks: BackgroundTasks) -> JobResponse:
    papers = db.get_papers(request.search_id, request.paper_ids)
    if len(papers) != len(set(request.paper_ids)):
        raise HTTPException(status_code=404, detail="部分候选文献不存在或不属于该检索")
    job_id = uuid.uuid4().hex
    db.create_job(job_id, request.search_id, request.paper_ids)
    background_tasks.add_task(_run_download_job, job_id, papers)
    return JobResponse(job_id=job_id, status="queued")


@app.get("/api/downloads/{job_id}")
async def get_download(job_id: str) -> dict[str, Any]:
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="下载任务不存在")
    return job


@app.post("/api/downloads/{job_id}/retry/{paper_id}", response_model=JobResponse)
async def retry_download(job_id: str, paper_id: str, background_tasks: BackgroundTasks) -> JobResponse:
    raw = db.prepare_retry(job_id, paper_id)
    if not raw:
        raise HTTPException(status_code=409, detail="仅可重试当前任务中需要机构登录的文献")
    background_tasks.add_task(_run_download_retry, job_id, Paper.model_validate(raw))
    return JobResponse(job_id=job_id, status="running")


class BrowserOpenRequest(BaseModel):
    url: HttpUrl


@app.post("/api/browser/open")
async def open_browser(request: BrowserOpenRequest) -> dict[str, Any]:
    try:
        downloader.open_edge_for_login(str(request.url))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"ok": True, "message": "已使用校园网直连模式打开 Edge；登录完成后请关闭该窗口并重试下载。"}


def run() -> None:
    uvicorn.run("scholar_harbor.main:app", host="127.0.0.1", port=8765, reload=False)


if __name__ == "__main__":
    run()
