from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")


def _get(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _path(name: str, default: Path) -> Path:
    value = _get(name, str(default))
    return Path(os.path.expandvars(value)).expanduser()


DEFAULT_PDF_DIRECTORY = Path.home() / "ScholarHarbor_PDFs"


@dataclass(frozen=True)
class Settings:
    openalex_api_key: str = _get("OPENALEX_API_KEY")
    deepseek_api_key: str = _get("DEEPSEEK_API_KEY")
    deepseek_base_url: str = _get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    deepseek_model: str = _get("DEEPSEEK_MODEL", "deepseek-v4-flash")
    zotero_api_key: str = _get("ZOTERO_API_KEY")
    zotero_library_id: str = _get("ZOTERO_LIBRARY_ID")
    zotero_collection_name: str = _get("ZOTERO_COLLECTION_NAME", "自动检索文献")
    pdf_directory: Path = _path("ZOTERO_PDF_DIRECTORY", DEFAULT_PDF_DIRECTORY)
    contact_email: str = _get("CONTACT_EMAIL")
    network_mode: str = _get("NETWORK_MODE", "auto")
    institutional_access_mode: str = _get("INSTITUTIONAL_ACCESS_MODE", "direct")
    publisher_browser_proxy_mode: str = _get("PUBLISHER_BROWSER_PROXY_MODE", "system")
    publisher_proxy_server: str = _get("PUBLISHER_PROXY_SERVER")
    edge_channel: str = _get("EDGE_CHANNEL", "msedge")
    edge_download_directory: Path = _path(
        "EDGE_DOWNLOAD_DIRECTORY", DEFAULT_PDF_DIRECTORY / "_incoming"
    )
    acs_institution_sso_url: str = _get("ACS_INSTITUTION_SSO_URL", "https://pubs.acs.org/")
    data_directory: Path = ROOT / "data"

    @property
    def database_path(self) -> Path:
        return self.data_directory / "scholar_harbor.db"

    @property
    def browser_profile(self) -> Path:
        return self.data_directory / "browser-profile"

    @property
    def publisher_browser_profile(self) -> Path:
        return self.data_directory / "publisher-edge-profile"

    @property
    def acs_browser_profile(self) -> Path:
        return self.data_directory / "acs-edge-profile"

    @property
    def publisher_direct_edge_profile(self) -> Path:
        return self.data_directory / "publisher-direct-edge-profile"

    @property
    def acs_extension_directory(self) -> Path:
        return ROOT / "edge-extension"

    def ensure_directories(self) -> None:
        self.data_directory.mkdir(parents=True, exist_ok=True)
        self.pdf_directory.mkdir(parents=True, exist_ok=True)
        self.edge_download_directory.mkdir(parents=True, exist_ok=True)


settings = Settings()
