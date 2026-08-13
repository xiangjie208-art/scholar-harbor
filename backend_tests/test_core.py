from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
import httpx
from pypdf import PdfWriter

from scholar_harbor.db import Database
from scholar_harbor.config import settings
from scholar_harbor.downloader import PaperDownloader, safe_filename, validate_pdf
from scholar_harbor.downloader import DownloadError, NeedsLoginError
from scholar_harbor.models import Paper
from scholar_harbor.openalex import OpenAlexClient, normalize_doi, reconstruct_abstract, retry_delay
from scholar_harbor.zotero import ZoteroClient


def sample_paper() -> Paper:
    return Paper(
        id="W123",
        title="Single Molecule Detection with Nanopores",
        authors=["Ada Lovelace"],
        year=2025,
        doi="10.1234/example",
    )


def test_reconstruct_abstract_and_doi() -> None:
    assert reconstruct_abstract({"Single": [0], "molecule": [1], "works": [2]}) == "Single molecule works"
    assert normalize_doi("https://doi.org/10.1000/ABC") == "10.1000/abc"


def test_openalex_retry_delay_is_bounded() -> None:
    request = httpx.Request("GET", "https://api.openalex.org/works")
    numeric = httpx.Response(429, request=request, headers={"Retry-After": "120"})
    invalid = httpx.Response(503, request=request, headers={"Retry-After": "later"})
    assert retry_delay(numeric, 0) == 30
    assert retry_delay(invalid, 2) == 4


def test_safe_filename() -> None:
    name = safe_filename(sample_paper())
    assert name.startswith("Lovelace_2025_")
    assert name.endswith(".pdf")
    assert ":" not in name


def test_validate_pdf(tmp_path: Path) -> None:
    path = tmp_path / "paper.pdf"
    writer = PdfWriter()
    for _ in range(8):
        writer.add_blank_page(width=612, height=792)
    with path.open("wb") as handle:
        writer.write(handle)
    # Pad a valid synthetic PDF beyond the conservative minimum size.
    with path.open("ab") as handle:
        handle.write(b" " * 6000)
    digest, detail = validate_pdf(path, sample_paper())
    assert len(digest) == 64
    assert detail == "8 pages"


def test_database_roundtrip(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.db")
    database.initialize()
    paper = sample_paper().model_dump()
    database.save_search("s1", "single molecule", {"english_query": "single molecule"}, [paper])
    loaded = database.get_papers("s1", ["W123"])
    assert loaded[0]["doi"] == "10.1234/example"
    database.create_job("j1", "s1", ["W123"])
    database.set_job_running("j1")
    database.update_job_item("j1", "W123", "complete", "ok", "D:/paper.pdf", "ABCD2345")
    job = database.get_job("j1")
    assert job and job["status"] == "complete"
    assert job["items"][0]["zotero_key"] == "ABCD2345"


def test_acs_pdf_candidate() -> None:
    paper = sample_paper().model_copy(update={"doi": "10.1021/acs.langmuir.7b03163"})
    assert PaperDownloader._publisher_candidates(paper)[0] == "https://pubs.acs.org/doi/pdf/10.1021/acs.langmuir.7b03163"


def test_wiley_normal_edge_uses_article_page_for_login() -> None:
    paper = sample_paper().model_copy(update={"doi": "10.1002/anie.201702979"})
    assert PaperDownloader._normal_edge_url(paper) == "https://onlinelibrary.wiley.com/doi/10.1002/anie.201702979"


def test_wiley_candidates_use_official_pdf_route_first() -> None:
    paper = sample_paper().model_copy(update={"doi": "10.1002/anie.202423801"})
    assert PaperDownloader._publisher_candidates(paper)[:2] == [
        "https://onlinelibrary.wiley.com/doi/pdf/10.1002/anie.202423801",
        "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1002/anie.202423801?download=true",
    ]


def test_windows_system_proxy_parses_protocol_map(monkeypatch) -> None:
    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            pass

    monkeypatch.setattr("scholar_harbor.downloader.os.name", "nt")
    monkeypatch.setattr("scholar_harbor.downloader.winreg.OpenKey", lambda *_args: Key())
    monkeypatch.setattr(
        "scholar_harbor.downloader.winreg.QueryValueEx",
        lambda _key, name: (1, 1) if name == "ProxyEnable" else ("http=127.0.0.1:7897;https=127.0.0.1:7898", 1),
    )
    assert PaperDownloader._windows_system_proxy() == "http://127.0.0.1:7898"


def test_journal_quality_changes_composite_rank() -> None:
    stronger_source = sample_paper().model_copy(update={
        "id": "W1",
        "work_type": "article",
        "topic_score": 80,
        "source_metrics": {"h_index": 500, "two_year_mean_citedness": 12},
    })
    weaker_source = sample_paper().model_copy(update={
        "id": "W2",
        "work_type": "article",
        "topic_score": 80,
        "source_metrics": {"h_index": 20, "two_year_mean_citedness": 1},
    })
    papers = [weaker_source, stronger_source]
    OpenAlexClient.rank(papers)
    assert papers[0].id == "W1"
    assert papers[0].source_quality_score > papers[1].source_quality_score
    assert papers[0].relevance_score > papers[1].relevance_score


def test_database_prepares_login_retry(tmp_path: Path) -> None:
    database = Database(tmp_path / "retry.db")
    database.initialize()
    database.save_search("s1", "single molecule", {"english_query": "single molecule"}, [sample_paper().model_dump()])
    database.create_job("j1", "s1", ["W123"])
    database.update_job_item("j1", "W123", "needs_login", "HTTP 403")
    raw = database.prepare_retry("j1", "W123")
    job = database.get_job("j1")
    assert raw and raw["id"] == "W123"
    assert job and job["status"] == "running"
    assert job["items"][0]["status"] == "checking_zotero"


def test_acs_profile_downloads_pdfs_instead_of_opening_viewer(tmp_path: Path) -> None:
    downloader = PaperDownloader(replace(settings, data_directory=tmp_path))
    downloader._configure_acs_pdf_downloads()
    preferences = json.loads((tmp_path / "acs-edge-profile" / "Default" / "Preferences").read_text("utf-8"))
    assert preferences["plugins"]["always_open_pdf_externally"] is True
    assert preferences["download"]["default_directory"] == str(settings.edge_download_directory.resolve())
    assert preferences["download"]["prompt_for_download"] is False


def test_normal_edge_profile_downloads_pdfs_instead_of_opening_viewer(tmp_path: Path) -> None:
    downloader = PaperDownloader(replace(settings, data_directory=tmp_path))
    downloader._configure_pdf_downloads(tmp_path / "browser-profile")
    preferences = json.loads((tmp_path / "browser-profile" / "Default" / "Preferences").read_text("utf-8"))
    assert preferences["plugins"]["always_open_pdf_externally"] is True
    assert preferences["download"]["default_directory"] == str(settings.edge_download_directory.resolve())
    assert preferences["download"]["prompt_for_download"] is False


def test_publisher_direct_profile_keeps_pdf_viewer_for_automated_save(tmp_path: Path) -> None:
    downloader = PaperDownloader(replace(settings, data_directory=tmp_path))
    profile = tmp_path / "publisher-direct-edge-profile"
    downloader._configure_pdf_viewer(profile)
    preferences = json.loads((profile / "Default" / "Preferences").read_text("utf-8"))
    assert preferences["plugins"]["always_open_pdf_externally"] is False
    assert preferences["download"]["default_directory"] == str(settings.edge_download_directory.resolve())
    assert preferences["download"]["prompt_for_download"] is False


async def test_publisher_collector_accepts_valid_pdf_with_tmp_extension(tmp_path: Path) -> None:
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    source = tmp_path / "source.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    with source.open("wb") as handle:
        writer.write(handle)
    with source.open("ab") as handle:
        handle.write(b" " * 6000)
    temporary_pdf = incoming / "edge-random-name.tmp"
    shutil.copy2(source, temporary_pdf)
    target = tmp_path / "final.pdf"

    await PaperDownloader._collect_new_pdf(
        [incoming], {}, sample_paper(), target, timeout=3,
    )

    assert target.read_bytes()[:5] == b"%PDF-"
    assert not temporary_pdf.exists()


def test_close_edge_profile_targets_only_scholar_harbor_profile(tmp_path: Path, monkeypatch) -> None:
    captured: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: object) -> None:
        captured.append(command)

    monkeypatch.setattr("scholar_harbor.downloader.subprocess.run", fake_run)
    PaperDownloader._close_edge_profile(tmp_path / "publisher-edge-profile")
    assert len(captured) == 1
    script = captured[0][-1]
    assert "msedge.exe" in script
    assert "publisher-edge-profile" in script
    assert "Stop-Process" in script


async def test_acs_uses_normal_edge_download_flow(tmp_path: Path, monkeypatch) -> None:
    downloader = PaperDownloader(replace(settings, data_directory=tmp_path, pdf_directory=tmp_path))
    paper = sample_paper().model_copy(update={"doi": "10.1021/acs.langmuir.7b03163"})
    attempts: list[str] = []

    async def fake_normal_edge(_paper: Paper, _target: Path) -> None:
        attempts.append(_paper.doi)

    monkeypatch.setattr(downloader, "_download_acs_with_normal_edge", fake_normal_edge)
    await downloader.download(paper, interactive_browser=True)
    assert attempts == ["10.1021/acs.langmuir.7b03163"]


def test_publisher_direct_candidates_prioritize_known_pdf_routes() -> None:
    aps = sample_paper().model_copy(update={"doi": "10.1103/revmodphys.80.839"})
    oup = sample_paper().model_copy(update={"doi": "10.1093/nar/gkl754"})
    aps_failed = [
        "http://link.aps.org/pdf/10.1103/RevModPhys.80.839",
        "https://doi.org/10.1103/revmodphys.80.839",
    ]
    oup_failed = [
        "https://academic.oup.com/nar/article-pdf/34/22/6425/11218686/gkl754.pdf",
        "https://doi.org/10.1093/nar/gkl754",
    ]

    assert PaperDownloader._publisher_direct_edge_candidates(aps, aps_failed)[:2] == [
        "https://link.aps.org/pdf/10.1103/revmodphys.80.839",
        "http://link.aps.org/pdf/10.1103/RevModPhys.80.839",
    ]
    assert PaperDownloader._publisher_direct_edge_candidates(oup, oup_failed)[0] == oup_failed[0]


@pytest.mark.parametrize("doi", ["10.1002/anie.200454228", "10.1103/revmodphys.80.839", "10.1093/nar/gkl754"])
async def test_publisher_failure_uses_direct_edge_fallback(tmp_path: Path, monkeypatch, doi: str) -> None:
    downloader = PaperDownloader(replace(settings, data_directory=tmp_path, pdf_directory=tmp_path))
    paper = sample_paper().model_copy(update={"doi": doi})
    opened: list[str] = []

    async def fake_candidates(_paper: Paper) -> list[str]:
        return ["https://example.test/not-a-pdf"]

    async def fail_download(_url: str, _target: Path, _paper: Paper) -> None:
        raise DownloadError("HTTP 403")

    async def fake_publisher(_paper: Paper, target: Path, failed_urls: list[str]) -> None:
        opened.append(_paper.doi)
        assert failed_urls == ["https://example.test/not-a-pdf"]
        target.write_bytes(b"downloaded")

    monkeypatch.setattr(downloader, "candidates", fake_candidates)
    monkeypatch.setattr(downloader, "_download_url", fail_download)
    monkeypatch.setattr(downloader, "_download_with_publisher_direct_edge", fake_publisher)
    path = await downloader.download(paper)
    assert path.read_bytes() == b"downloaded"
    assert opened == [paper.doi]


async def test_download_uses_openalex_pdf_before_metadata_queries(tmp_path: Path, monkeypatch) -> None:
    downloader = PaperDownloader(replace(settings, pdf_directory=tmp_path))
    paper = sample_paper().model_copy(update={"pdf_url": "https://repository.test/paper.pdf"})
    calls: list[str] = []

    async def fake_download(url: str, target: Path, candidate: Paper, visited=None) -> None:
        calls.append(url)
        target.write_bytes(b"downloaded")

    async def unexpected_candidates(candidate: Paper) -> list[str]:
        raise AssertionError("metadata candidates should not be requested after the fast path succeeds")

    monkeypatch.setattr(downloader, "_download_url", fake_download)
    monkeypatch.setattr(downloader, "candidates", unexpected_candidates)
    path = await downloader.download(paper)
    assert path.read_bytes() == b"downloaded"
    assert calls == ["https://repository.test/paper.pdf"]


async def test_download_continues_after_network_failure(tmp_path: Path, monkeypatch) -> None:
    downloader = PaperDownloader(replace(settings, pdf_directory=tmp_path))
    paper = sample_paper().model_copy(update={"pdf_url": "https://bad.test/paper.pdf"})
    calls: list[str] = []

    async def fake_download(url: str, target: Path, candidate: Paper, visited=None) -> None:
        calls.append(url)
        if "bad.test" in url:
            request = httpx.Request("GET", url)
            raise httpx.ConnectError("offline", request=request)
        target.write_bytes(b"fallback")

    async def fallback_candidates(candidate: Paper) -> list[str]:
        return [candidate.pdf_url, "https://good.test/paper.pdf"]

    monkeypatch.setattr(downloader, "_download_url", fake_download)
    monkeypatch.setattr(downloader, "candidates", fallback_candidates)
    path = await downloader.download(paper)
    assert path.read_bytes() == b"fallback"
    assert calls == ["https://bad.test/paper.pdf", "https://good.test/paper.pdf"]


def test_zotero_doi_match_is_exact() -> None:
    items = [
        {"key": "WRONG", "data": {"DOI": "10.1234/example.supplement"}},
        {"key": "RIGHT", "data": {"DOI": "10.1234/EXAMPLE"}},
    ]
    assert ZoteroClient._exact_doi_key(items, "10.1234/example") == "RIGHT"


def test_database_recovers_interrupted_downloads(tmp_path: Path) -> None:
    database = Database(tmp_path / "recovery.db")
    database.initialize()
    database.save_search("s1", "single molecule", {"english_query": "single molecule"}, [sample_paper().model_dump()])
    database.create_job("j1", "s1", ["W123"])
    database.update_job_item("j1", "W123", "browser_login", "waiting")
    database.recover_interrupted_jobs()
    job = database.get_job("j1")
    assert job and job["status"] == "complete"
    assert job["items"][0]["status"] == "needs_login"
    assert "重试" in job["items"][0]["message"]
