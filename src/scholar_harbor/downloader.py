from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import time
import winreg
from pathlib import Path
from typing import Iterable
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright
from pypdf import PdfReader

from .config import Settings
from .models import Paper


class DownloadError(RuntimeError):
    pass


class NeedsLoginError(DownloadError):
    pass


def safe_filename(paper: Paper) -> str:
    author = paper.authors[0].split()[-1] if paper.authors else "Unknown"
    title = re.sub(r"[^\w\- ]+", "", paper.title, flags=re.UNICODE)
    title = re.sub(r"\s+", "_", title).strip("_")[:90] or "paper"
    suffix = re.sub(r"[^\w.-]+", "_", paper.doi.rsplit("/", 1)[-1])[:35] if paper.doi else paper.id
    return f"{author}_{paper.year or 'n.d.'}_{title}_{suffix}.pdf"


def validate_pdf(path: Path, paper: Paper) -> tuple[str, str]:
    if path.stat().st_size < 5_000:
        raise DownloadError("文件过小，不像有效论文 PDF")
    with path.open("rb") as handle:
        if handle.read(5) != b"%PDF-":
            raise DownloadError("下载内容不是 PDF（可能是登录页或验证码页）")
    try:
        reader = PdfReader(str(path))
        if not reader.pages:
            raise DownloadError("PDF 没有可读取页面")
        excerpt = " ".join((page.extract_text() or "") for page in reader.pages[:3]).lower().strip()
    except DownloadError:
        raise
    except Exception as exc:
        raise DownloadError(f"PDF 结构校验失败：{exc}") from exc
    doi_match = bool(paper.doi and paper.doi.lower() in excerpt.replace("https://doi.org/", ""))
    title_words = [w.lower() for w in re.findall(r"[A-Za-z]{5,}", paper.title)[:8]]
    title_hits = sum(word in excerpt for word in title_words)
    if excerpt and not doi_match and title_words and title_hits < min(2, len(title_words)):
        raise DownloadError("PDF 首页与目标文献题名/DOI 不匹配")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return digest, f"{len(reader.pages)} pages"


class PaperDownloader:
    def __init__(self, settings: Settings):
        self.settings = settings
        user_agent = "ScholarHarbor/0.1"
        if settings.contact_email:
            user_agent += f" (mailto:{settings.contact_email})"
        self.headers = {
            "User-Agent": user_agent,
            "Accept": "application/pdf,text/html;q=0.9,*/*;q=0.8",
        }

    def _http_client_options(self) -> dict[str, object]:
        options: dict[str, object] = {"trust_env": True, "headers": self.headers}
        proxy = self._windows_system_proxy()
        if proxy:
            options["proxy"] = proxy
        return options

    @staticmethod
    def _windows_system_proxy() -> str:
        if os.name != "nt":
            return ""
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
        except OSError:
            return ""
        if not enabled or not str(server).strip():
            return ""
        value = str(server).strip()
        if "=" in value:
            entries = dict(
                entry.split("=", 1)
                for entry in value.split(";")
                if "=" in entry
            )
            value = entries.get("https") or entries.get("http") or ""
        if not value:
            return ""
        return value if "://" in value else f"http://{value}"

    @staticmethod
    def _expand_candidates(urls: Iterable[str | None]) -> list[str]:
        expanded: list[str] = []
        for url in urls:
            if not url:
                continue
            pmc_match = re.search(r"/(?:pmc/)?articles/(?:PMC)?(\d+)", url, flags=re.I)
            if pmc_match:
                expanded.append(f"https://europepmc.org/articles/PMC{pmc_match.group(1)}?pdf=render")
                expanded.append(f"https://pmc.ncbi.nlm.nih.gov/articles/PMC{pmc_match.group(1)}/")
            expanded.append(url)
        return list(dict.fromkeys(expanded))

    def immediate_candidates(self, paper: Paper) -> list[str]:
        """Return URLs OpenAlex already supplied, without another network round trip."""
        return self._expand_candidates([paper.pdf_url, *paper.pdf_urls])

    async def candidates(self, paper: Paper) -> list[str]:
        unpaywall, crossref = await asyncio.gather(
            self._unpaywall_candidates(paper),
            self._crossref_pdf_candidates(paper),
        )
        return self._expand_candidates([
            *self.immediate_candidates(paper),
            *unpaywall,
            *self._publisher_candidates(paper),
            *crossref,
        ])

    async def _unpaywall_candidates(self, paper: Paper) -> list[str]:
        if not paper.doi or not self.settings.contact_email:
            return []
        try:
            async with httpx.AsyncClient(timeout=15, **self._http_client_options()) as client:
                response = await client.get(
                    f"https://api.unpaywall.org/v2/{quote(paper.doi, safe='')}",
                    params={"email": self.settings.contact_email},
                )
                response.raise_for_status()
            locations = response.json().get("oa_locations") or []
            repositories = [location for location in locations if location.get("host_type") == "repository"]
            publishers = [location for location in locations if location.get("host_type") != "repository"]
            return [
                url
                for location in [*repositories, *publishers]
                for url in (location.get("url_for_pdf"), location.get("url"))
                if url
            ]
        except (httpx.HTTPError, ValueError, TypeError):
            return []

    async def _crossref_pdf_candidates(self, paper: Paper) -> list[str]:
        if not paper.doi:
            return []
        try:
            async with httpx.AsyncClient(timeout=25, **self._http_client_options()) as client:
                response = await client.get(f"https://api.crossref.org/works/{quote(paper.doi, safe='')}")
                response.raise_for_status()
            links = response.json().get("message", {}).get("link") or []
            return [
                str(link.get("URL"))
                for link in links
                if link.get("URL") and link.get("content-type") == "application/pdf"
            ]
        except Exception:
            return []

    @staticmethod
    def _publisher_candidates(paper: Paper) -> list[str]:
        if not paper.doi:
            return []
        doi = paper.doi
        urls = [f"https://doi.org/{doi}"]
        if doi.startswith("10.1002/"):
            urls[0:0] = [
                f"https://onlinelibrary.wiley.com/doi/pdf/{doi}",
                f"https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}?download=true",
            ]
        if doi.startswith("10.1021/"):
            urls.insert(0, f"https://pubs.acs.org/doi/pdf/{doi}")
        if doi.startswith("10.1016/") and "sciencedirect.com/science/article/pii/" in paper.url:
            pii = paper.url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
            urls.insert(0, f"https://www.sciencedirect.com/science/article/pii/{pii}/pdfft")
        return urls

    async def download(self, paper: Paper, interactive_browser: bool = False) -> Path:
        target = self.settings.pdf_directory / safe_filename(paper)
        if target.exists():
            validate_pdf(target, paper)
            return target
        if paper.doi.startswith("10.1021/"):
            await self._download_acs_with_normal_edge(paper, target)
            return target
        errors: list[str] = []
        attempted: set[str] = set()
        failed_urls: list[str] = []

        # OpenAlex often already provides a repository PDF. Try it before
        # waiting for Unpaywall and Crossref metadata requests.
        for url in self.immediate_candidates(paper):
            try:
                await self._download_url(url, target, paper)
                return target
            except (DownloadError, httpx.HTTPError, OSError) as exc:
                errors.append(f"{url}: {exc}")
                failed_urls.append(url)
            attempted.add(url)
        for url in await self.candidates(paper):
            if url in attempted:
                continue
            try:
                await self._download_url(url, target, paper)
                return target
            except (DownloadError, httpx.HTTPError, OSError) as exc:
                errors.append(f"{url}: {exc}")
                failed_urls.append(url)
        try:
            await self._download_with_publisher_direct_edge(paper, target, failed_urls)
            return target
        except (DownloadError, OSError) as exc:
            errors.append(f"出版社校园直连 Edge: {exc}")
        brief = "；".join(errors[-3:])
        raise NeedsLoginError(f"开放来源、出版社地址和校园网直连 Edge 均未取得 PDF。请确认机构订阅范围及校园网/VPN 状态。{brief}")

    @staticmethod
    def _publisher_direct_edge_candidates(paper: Paper, failed_urls: Iterable[str]) -> list[str]:
        urls: list[str] = []
        if paper.doi.startswith("10.1002/"):
            # Wiley's /doi/pdf/ route is an HTML wrapper around this iframe.
            urls.append(f"https://onlinelibrary.wiley.com/doi/pdfdirect/{paper.doi}")
        if paper.doi.startswith("10.1103/"):
            urls.append(f"https://link.aps.org/pdf/{paper.doi}")
        urls.extend(failed_urls)
        urls.extend([paper.pdf_url, *paper.pdf_urls])

        unique = [
            url for url in dict.fromkeys(urls)
            if url and url.lower().startswith(("http://", "https://"))
        ]
        pdf_markers = (
            ".pdf", "/pdf/", "/pdfdirect/", "/article-pdf/",
            "/pdfft", "/epdf/", "download=pdf", "type=pdf",
        )
        direct = [url for url in unique if any(marker in url.lower() for marker in pdf_markers)]
        landing = [url for url in unique if url not in direct and "doi.org/" not in url.lower()]
        doi = [url for url in unique if url not in direct and url not in landing]
        return [*direct, *landing, *doi][:4]

    async def _download_with_publisher_direct_edge(
        self, paper: Paper, target: Path, failed_urls: Iterable[str],
    ) -> None:
        candidates = self._publisher_direct_edge_candidates(paper, failed_urls)
        if not candidates:
            raise NeedsLoginError("没有可供 Edge 尝试的出版社地址")
        profile = self.settings.publisher_direct_edge_profile
        downloads = [self.settings.edge_download_directory.resolve(), (Path.home() / "Downloads").resolve()]
        for directory in downloads:
            directory.mkdir(parents=True, exist_ok=True)
        script = Path(__file__).resolve().parents[2] / "scripts" / "publisher_direct_edge.ps1"
        if not script.is_file():
            raise DownloadError("出版社 Edge 自动保存脚本不存在")

        edge_errors: list[str] = []
        for url in candidates:
            before = {
                path.resolve(): (path.stat().st_mtime_ns, path.stat().st_size)
                for directory in downloads
                for path in directory.iterdir()
                if path.is_file()
            }
            await asyncio.to_thread(self._close_edge_profile, profile)
            self._configure_pdf_viewer(profile)
            command = [
                "powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(script),
                "-Profile", str(profile.resolve()),
                "-Url", url,
                "-DownloadDirectory", str(self.settings.edge_download_directory.resolve()),
                "-TimeoutSeconds", "60",
            ]
            try:
                result = await asyncio.to_thread(
                    subprocess.run, command, check=False, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=75,
                )
                script_error = ""
                if result.returncode != 0:
                    output = (result.stdout or "") + "\n" + (result.stderr or "")
                    script_error = next(
                        (line.split("|", 1)[1] for line in output.splitlines() if line.startswith("ERROR|")),
                        "校园直连窗口未取得 PDF",
                    )
                try:
                    # The file is the source of truth. Edge can invalidate its
                    # UI element immediately after a successful Save click.
                    await self._collect_new_pdf(
                        downloads, before, paper, target,
                        timeout=10 if script_error else 60,
                    )
                    return
                except NeedsLoginError as exc:
                    edge_errors.append(f"{url}: {script_error or exc}")
            except subprocess.TimeoutExpired:
                edge_errors.append(f"{url}: 等待 Edge 超时")
            finally:
                await asyncio.to_thread(self._close_edge_profile, profile)
        raise NeedsLoginError("；".join(edge_errors[-2:]))

    @staticmethod
    async def _collect_new_pdf(
        directories: list[Path], before: dict[Path, tuple[int, int]],
        paper: Paper, target: Path, timeout: int,
    ) -> None:
        stable_sizes: dict[Path, tuple[int, int]] = {}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            candidates: list[Path] = []
            for directory in directories:
                for path in directory.iterdir():
                    # Edge's PDF viewer may finish its Save operation while
                    # retaining a random .tmp name. Stability plus strict PDF
                    # validation below decides whether the file is usable.
                    if not path.is_file() or path.suffix.lower() in {".crdownload", ".part"}:
                        continue
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    if before.get(path.resolve()) == (stat.st_mtime_ns, stat.st_size):
                        continue
                    previous_size, stable = stable_sizes.get(path, (-1, 0))
                    stable_sizes[path] = (stat.st_size, stable + 1 if previous_size == stat.st_size else 0)
                    if stable_sizes[path][1] >= 1:
                        candidates.append(path)
            for candidate in sorted(candidates, key=lambda path: path.stat().st_mtime, reverse=True):
                try:
                    validate_pdf(candidate, paper)
                except (DownloadError, OSError):
                    continue
                part = target.with_suffix(".pdf.part")
                try:
                    shutil.copy2(candidate, part)
                    validate_pdf(part, paper)
                    os.replace(part, target)
                    if candidate.resolve() != target.resolve():
                        candidate.unlink(missing_ok=True)
                    return
                finally:
                    part.unlink(missing_ok=True)
            await asyncio.sleep(1)
        raise NeedsLoginError("Edge 已打开出版社地址，但未发现完成的 PDF 文件")

    async def _download_url(
        self,
        url: str,
        target: Path,
        paper: Paper,
        visited: set[str] | None = None,
    ) -> None:
        visited = set() if visited is None else visited
        if url in visited or len(visited) >= 5:
            raise DownloadError("PDF 地址重定向循环或层级过深")
        visited.add(url)
        part = target.with_suffix(".pdf.part")
        try:
            async with httpx.AsyncClient(
                timeout=60,
                follow_redirects=True,
                **self._http_client_options(),
            ) as client:
                async with client.stream("GET", url) as response:
                    if response.status_code in {401, 403}:
                        raise NeedsLoginError(f"需要机构登录（HTTP {response.status_code}）")
                    response.raise_for_status()
                    content_type = response.headers.get("content-type", "").lower()
                    with part.open("wb") as handle:
                        async for chunk in response.aiter_bytes():
                            handle.write(chunk)
                            if handle.tell() > 100 * 1024 * 1024:
                                raise DownloadError("文件超过 100 MB 安全上限")
            if "html" in content_type:
                html = part.read_text("utf-8", errors="ignore")
                pdf_url = self._pdf_from_html(html, str(response.url))
                part.unlink(missing_ok=True)
                if not pdf_url or pdf_url == url:
                    raise NeedsLoginError("落地页没有暴露可下载 PDF")
                await self._download_url(pdf_url, target, paper, visited)
                return
            validate_pdf(part, paper)
            os.replace(part, target)
        except httpx.HTTPError as exc:
            raise DownloadError(f"网络请求失败：{exc}") from exc
        except Exception:
            raise
        finally:
            part.unlink(missing_ok=True)

    @staticmethod
    def _pdf_from_html(html: str, base_url: str) -> str:
        soup = BeautifulSoup(html, "html.parser")
        for key in ("citation_pdf_url", "eprints.document_url", "wkhealth_pdf_url"):
            tag = soup.find("meta", attrs={"name": re.compile(f"^{re.escape(key)}$", re.I)})
            if tag and tag.get("content"):
                return str(httpx.URL(base_url).join(tag["content"]))
        for link in soup.find_all("a", href=True):
            href = str(link["href"])
            text = link.get_text(" ", strip=True).lower()
            if ".pdf" in href.lower() or "download pdf" in text or text == "pdf":
                return str(httpx.URL(base_url).join(href))
        return ""

    async def _download_with_edge(self, paper: Paper, target: Path, interactive: bool = False) -> None:
        is_acs = paper.doi.startswith("10.1021/")
        target_url = (
            f"https://pubs.acs.org/doi/pdf/{paper.doi}"
            if is_acs
            else paper.url or (f"https://doi.org/{paper.doi}" if paper.doi else "")
        )
        start_url = self.settings.acs_institution_sso_url if is_acs else target_url
        if not target_url:
            raise DownloadError("没有出版社落地地址")
        part = target.with_suffix(".pdf.part")
        incoming = self.settings.data_directory / "incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as playwright:
            try:
                context = await playwright.chromium.launch_persistent_context(
                    str(self.settings.browser_profile),
                    channel=self.settings.edge_channel,
                    headless=not interactive,
                    args=["--no-proxy-server"],
                    accept_downloads=True,
                    downloads_path=str(incoming),
                )
            except Exception as exc:
                raise DownloadError(f"无法启动 Edge 会话：{exc}") from exc
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                loop = asyncio.get_running_loop()
                download_future: asyncio.Future = loop.create_future()

                def capture_download(download: object) -> None:
                    if not download_future.done():
                        download_future.set_result(download)

                page.on("download", capture_download)
                try:
                    response = await page.goto(start_url, wait_until="domcontentloaded", timeout=45_000)
                except Exception:
                    if not interactive:
                        raise
                    response = None
                if not interactive:
                    if response and response.status in {401, 403}:
                        raise NeedsLoginError(f"机构页面返回 HTTP {response.status}")
                    await self._save_pdf_from_page(context, page, paper, part, target)
                    return

                deadline = time.monotonic() + 180
                attempted_urls: dict[str, float] = {}
                while time.monotonic() < deadline:
                    if download_future.done():
                        download = download_future.result()
                        await download.save_as(str(part))
                        validate_pdf(part, paper)
                        os.replace(part, target)
                        return
                    try:
                        html = await page.content()
                        pdf_url = self._pdf_from_html(html, page.url)
                        normalized_page_url = page.url.lower().split("?", 1)[0]
                        page_candidate = page.url if (
                            normalized_page_url.endswith(".pdf")
                            or "/doi/pdf/" in normalized_page_url
                            or normalized_page_url.endswith("/pdfft")
                        ) else ""
                        candidate = target_url if is_acs else (pdf_url or page_candidate)
                        if candidate:
                            absolute = str(httpx.URL(page.url).join(candidate))
                            now = time.monotonic()
                            if now - attempted_urls.get(absolute, 0) >= 5:
                                attempted_urls[absolute] = now
                                try:
                                    await self._save_pdf_response(context, absolute, paper, part, target)
                                    return
                                except DownloadError:
                                    pass
                    except Exception:
                        pass
                    await asyncio.sleep(2)
                raise NeedsLoginError("等待机构验证或 PDF 下载超时（3 分钟）")
            finally:
                part.unlink(missing_ok=True)
                await context.close()

    async def _download_acs_with_normal_edge(self, paper: Paper, target: Path) -> None:
        await self._download_with_normal_edge(paper, target, acs=True)

    async def _download_with_normal_edge(self, paper: Paper, target: Path, acs: bool = False) -> None:
        downloads = self.settings.edge_download_directory
        if not downloads.is_dir():
            raise DownloadError(f"Edge 下载目录不存在：{downloads}")
        before = {
            path.resolve(): (path.stat().st_mtime_ns, path.stat().st_size)
            for path in downloads.iterdir()
            if path.is_file()
        }
        started_at = time.time() - 2
        profile = self.settings.acs_browser_profile if acs else self.settings.publisher_browser_profile
        try:
            if acs:
                start_url = f"https://pubs.acs.org/doi/pdf/{paper.doi}?download=1"
                self.open_acs_edge(start_url)
            else:
                start_url = self._normal_edge_url(paper)
                self.open_normal_edge(start_url)
            stable_sizes: dict[Path, tuple[int, int]] = {}
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                candidates: list[Path] = []
                for path in downloads.iterdir():
                    if path.suffix.lower() in {".crdownload", ".tmp", ".part"}:
                        continue
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    previous = before.get(path.resolve())
                    if stat.st_mtime < started_at or previous == (stat.st_mtime_ns, stat.st_size):
                        continue
                    last_size, unchanged = stable_sizes.get(path, (-1, 0))
                    stable_sizes[path] = (stat.st_size, unchanged + 1 if last_size == stat.st_size else 0)
                    if stable_sizes[path][1] >= 1:
                        candidates.append(path)
                for candidate in sorted(candidates, key=lambda item: item.stat().st_mtime, reverse=True):
                    try:
                        validate_pdf(candidate, paper)
                    except (DownloadError, OSError):
                        continue
                    part = target.with_suffix(".pdf.part")
                    try:
                        shutil.copy2(candidate, part)
                        validate_pdf(part, paper)
                        os.replace(part, target)
                        if candidate.resolve() != target.resolve():
                            candidate.unlink(missing_ok=True)
                        return
                    finally:
                        part.unlink(missing_ok=True)
                await asyncio.sleep(2)
            publisher = "ACS " if acs else ""
            raise NeedsLoginError(
                f"等待普通 Edge 自动下载{publisher}PDF 超时（5 分钟）。请确认校园代理具有该文献权限，且页面未要求验证码或交互确认。"
            )
        finally:
            await asyncio.to_thread(self._close_edge_profile, profile)

    @staticmethod
    def _normal_edge_url(paper: Paper) -> str:
        if paper.doi.startswith("10.1002/"):
            return f"https://onlinelibrary.wiley.com/doi/{paper.doi}"
        return paper.url or (f"https://doi.org/{paper.doi}" if paper.doi else paper.pdf_url)

    def open_normal_edge(self, url: str, debug_port: int | None = None) -> None:
        if not url:
            raise DownloadError("没有出版社落地地址")
        edge = self._find_edge()
        self.settings.publisher_browser_profile.mkdir(parents=True, exist_ok=True)
        self._configure_pdf_downloads(self.settings.publisher_browser_profile)
        args = [
            str(edge),
            f"--user-data-dir={self.settings.publisher_browser_profile}",
            "--disable-pdf-extension",
        ]
        if self.settings.publisher_browser_proxy_mode == "direct":
            args.append("--no-proxy-server")
        elif proxy_server := self._publisher_proxy_server():
            args.append(f"--proxy-server={proxy_server}")
        if debug_port is not None:
            args.extend([f"--remote-debugging-port={debug_port}", "--remote-debugging-address=127.0.0.1"])
        args.append(url)
        subprocess.Popen(
            args,
            close_fds=True,
        )

    def _publisher_proxy_server(self) -> str:
        if self.settings.publisher_proxy_server:
            return self.settings.publisher_proxy_server
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            return str(server).strip() if enabled else ""
        except OSError:
            return ""

    @staticmethod
    def _free_local_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            return int(listener.getsockname()[1])

    async def _trigger_pdf_download_in_normal_edge(self, debug_port: int, paper: Paper, target: Path) -> None:
        endpoint = f"http://127.0.0.1:{debug_port}"
        async with async_playwright() as playwright:
            browser = None
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    browser = await playwright.chromium.connect_over_cdp(endpoint, timeout=3_000)
                    break
                except Exception:
                    await asyncio.sleep(0.5)
            if browser is None:
                raise DownloadError("无法连接普通 Edge 下载会话")
            try:
                context = browser.contexts[0]
                page = context.pages[-1] if context.pages else await context.new_page()
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=45_000)
                except Exception:
                    pass
                candidates: list[str] = []
                try:
                    candidates = await page.evaluate(
                        """() => {
                            const values = [];
                            const add = (value) => {
                                if (!value) return;
                                try { values.push(new URL(value, document.baseURI).href); } catch {}
                            };
                            document.querySelectorAll('meta[name="citation_pdf_url" i], meta[name="wkhealth_pdf_url" i], meta[name="eprints.document_url" i]').forEach((node) => add(node.content));
                            document.querySelectorAll('a[href]').forEach((node) => {
                                const href = node.getAttribute('href') || '';
                                const label = (node.textContent || node.getAttribute('aria-label') || '').trim();
                                if (/pdf/i.test(label) || /(?:\\.pdf|\\/pdf|\\/epdf|\\/pdfdirect|\\/pdfft)(?:[/?#]|$)/i.test(href)) add(href);
                            });
                            return [...new Set(values)];
                        }"""
                    )
                except Exception:
                    pass
                candidates.extend(self._publisher_candidates(paper))
                candidates = list(dict.fromkeys(candidate for candidate in candidates if candidate))
                for candidate in candidates:
                    part = target.with_suffix(".pdf.part")
                    try:
                        async with page.expect_download(timeout=30_000) as download_info:
                            await page.evaluate("url => { window.location.href = url; }", candidate)
                        download = await download_info.value
                        await download.save_as(str(part))
                        validate_pdf(part, paper)
                        os.replace(part, target)
                        return
                    except Exception:
                        part.unlink(missing_ok=True)
                        continue
                raise NeedsLoginError("普通 Edge 已打开文章页，但未能触发 PDF 下载")
            finally:
                await browser.close()

    def open_acs_edge(self, url: str) -> None:
        edge = self._find_edge()
        self.settings.acs_browser_profile.mkdir(parents=True, exist_ok=True)
        self._configure_acs_pdf_downloads()
        extension = str(self.settings.acs_extension_directory.resolve())
        subprocess.Popen(
            [
                str(edge),
                f"--user-data-dir={self.settings.acs_browser_profile}",
                "--no-proxy-server",
                "--disable-pdf-extension",
                f"--disable-extensions-except={extension}",
                f"--load-extension={extension}",
                url,
            ],
            close_fds=True,
        )

    def _configure_acs_pdf_downloads(self) -> None:
        self._configure_pdf_downloads(self.settings.acs_browser_profile)

    def _configure_pdf_viewer(self, profile: Path) -> None:
        """Keep publisher PDFs in Edge's viewer so its Save button can be automated."""
        default_profile = profile / "Default"
        default_profile.mkdir(parents=True, exist_ok=True)
        preferences_path = default_profile / "Preferences"
        preferences: dict[str, object] = {}
        if preferences_path.is_file():
            try:
                loaded = json.loads(preferences_path.read_text("utf-8"))
                if isinstance(loaded, dict):
                    preferences = loaded
            except (OSError, json.JSONDecodeError):
                pass
        plugins = preferences.setdefault("plugins", {})
        if isinstance(plugins, dict):
            plugins["always_open_pdf_externally"] = False
        download = preferences.setdefault("download", {})
        if isinstance(download, dict):
            download["default_directory"] = str(self.settings.edge_download_directory.resolve())
            download["prompt_for_download"] = False
            download["directory_upgrade"] = True
        temporary = preferences_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(preferences, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, preferences_path)

    def _configure_pdf_downloads(self, profile: Path) -> None:
        default_profile = profile / "Default"
        default_profile.mkdir(parents=True, exist_ok=True)
        preferences_path = default_profile / "Preferences"
        preferences: dict[str, object] = {}
        if preferences_path.is_file():
            try:
                loaded = json.loads(preferences_path.read_text("utf-8"))
                if isinstance(loaded, dict):
                    preferences = loaded
            except (OSError, json.JSONDecodeError):
                pass
        expected_download_directory = str(self.settings.edge_download_directory.resolve())
        existing_plugins = preferences.get("plugins")
        existing_download = preferences.get("download")
        if (
            isinstance(existing_plugins, dict)
            and existing_plugins.get("always_open_pdf_externally") is True
            and isinstance(existing_download, dict)
            and existing_download.get("default_directory") == expected_download_directory
            and existing_download.get("prompt_for_download") is False
        ):
            return
        plugins = preferences.setdefault("plugins", {})
        if isinstance(plugins, dict):
            plugins["always_open_pdf_externally"] = True
        download = preferences.setdefault("download", {})
        if isinstance(download, dict):
            download["default_directory"] = expected_download_directory
            download["prompt_for_download"] = False
            download["directory_upgrade"] = True
        temporary = preferences_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(preferences, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, preferences_path)

    async def _save_pdf_from_page(self, context: object, page: object, paper: Paper, part: Path, target: Path) -> None:
        pdf_url = await page.locator('meta[name="citation_pdf_url"]').get_attribute("content")
        if not pdf_url:
            pdf_url = self._pdf_from_html(await page.content(), page.url)
        if not pdf_url:
            raise NeedsLoginError("Edge 尚未获得 PDF 下载链接")
        await self._save_pdf_response(context, str(httpx.URL(page.url).join(pdf_url)), paper, part, target)

    @staticmethod
    async def _save_pdf_response(context: object, url: str, paper: Paper, part: Path, target: Path) -> None:
        pdf_response = await context.request.get(url, timeout=60_000)
        if not pdf_response.ok:
            raise NeedsLoginError(f"PDF 请求返回 HTTP {pdf_response.status}")
        part.write_bytes(await pdf_response.body())
        validate_pdf(part, paper)
        os.replace(part, target)

    def open_edge_for_login(self, url: str) -> None:
        edge = self._find_edge()
        subprocess.Popen([str(edge), url], close_fds=True)

    @staticmethod
    def _close_edge_profile(profile: Path) -> None:
        # CIM can mojibake non-ASCII command lines on Windows. The profile
        # directory name is an ASCII project-owned identifier and remains
        # stable in the returned command line.
        profile_argument = profile.name
        escaped = profile_argument.replace("'", "''")
        command = (
            "$targets = Get-CimInstance Win32_Process -Filter \"Name = 'msedge.exe'\" "
            f"| Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains('{escaped}') }}; "
            "$targets | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-Command", command],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )

    @staticmethod
    def _find_edge() -> Path:
        candidates: Iterable[Path] = (
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
        )
        edge = next((path for path in candidates if path.is_file()), None)
        if not edge:
            raise DownloadError("未找到 Microsoft Edge")
        return edge


async def respectful_pause(seconds: float = 3.0) -> None:
    await asyncio.sleep(seconds)
