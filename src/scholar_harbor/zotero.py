from __future__ import annotations

import os
from typing import Any

import httpx

from .config import Settings
from .models import Paper


TYPE_MAP = {
    "article": "journalArticle",
    "review": "journalArticle",
    "preprint": "preprint",
    "dissertation": "thesis",
    "proceedings-article": "conferencePaper",
    "book-chapter": "bookSection",
    "book": "book",
}


class ZoteroClient:
    base_url = "https://api.zotero.org"
    local_base_url = "http://127.0.0.1:23119/api/users/0"

    def __init__(self, settings: Settings):
        self.settings = settings
        self._resolved_library_id = settings.zotero_library_id if settings.zotero_library_id.isdigit() else ""
        self._can_write: bool | None = None
        self._doi_index: dict[str, str] | None = None

    @property
    def configured(self) -> bool:
        return bool(self.settings.zotero_api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "Zotero-API-Key": self.settings.zotero_api_key,
            "Zotero-API-Version": "3",
            "Content-Type": "application/json",
        }

    def _url(self, suffix: str, library_id: str) -> str:
        return f"{self.base_url}/users/{library_id}/{suffix.lstrip('/')}"

    async def _resolve_library_id(self) -> str:
        if self._resolved_library_id:
            return self._resolved_library_id
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.get(f"{self.base_url}/keys/current", headers=self._headers())
            response.raise_for_status()
        payload = response.json()
        library_id = str(payload.get("userID") or "")
        self._can_write = bool(payload.get("access", {}).get("user", {}).get("write"))
        if not library_id.isdigit():
            raise RuntimeError("Zotero API 未返回有效的数字 User ID")
        self._resolved_library_id = library_id
        return library_id

    async def _ensure_writable(self) -> None:
        if self._can_write is None:
            async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
                response = await client.get(f"{self.base_url}/keys/current", headers=self._headers())
                response.raise_for_status()
            payload = response.json()
            self._resolved_library_id = str(payload.get("userID") or self._resolved_library_id)
            self._can_write = bool(payload.get("access", {}).get("user", {}).get("write"))
        if not self._can_write:
            raise RuntimeError("Zotero API Key 对个人文献库只有读取权限；请启用 Personal Library 的写入权限")

    async def status(self) -> dict[str, Any]:
        if not self.configured:
            return {"ok": False, "message": "未配置 Zotero API Key"}
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.get(f"{self.base_url}/keys/current", headers=self._headers())
        if response.is_success:
            payload = response.json()
            self._resolved_library_id = str(payload.get("userID") or "")
            writable = bool(payload.get("access", {}).get("user", {}).get("write"))
            self._can_write = writable
            message = "Zotero Web API 已连接（可写）" if writable else "Zotero Web API 已连接，但个人库为只读"
            return {"ok": True, "writable": writable, "message": message, "user_id": payload.get("userID")}
        return {"ok": False, "message": f"Zotero 返回 HTTP {response.status_code}"}

    async def find_by_doi(self, doi: str) -> str:
        if not doi:
            return ""
        normalized_doi = doi.strip().lower()
        local_key = await self._find_by_doi_local(normalized_doi)
        if local_key:
            return local_key
        library_id = await self._resolve_library_id()
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.get(
                self._url("items/top", library_id),
                headers=self._headers(),
                params={
                    "itemType": "-attachment",
                    "includeTrashed": 0,
                    "q": normalized_doi,
                    "qmode": "everything",
                    "limit": 100,
                    "format": "json",
                },
            )
            response.raise_for_status()
        return self._exact_doi_key(response.json(), normalized_doi)

    async def _find_by_doi_local(self, doi: str) -> str:
        try:
            async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
                response = await client.get(
                    f"{self.local_base_url}/items",
                    headers={"Zotero-API-Version": "3"},
                    params={
                        "itemType": "-attachment",
                        "includeTrashed": 0,
                        "q": doi,
                        "qmode": "everything",
                        "limit": 100,
                    },
                )
                response.raise_for_status()
            return self._exact_doi_key(response.json(), doi)
        except (httpx.HTTPError, ValueError, TypeError):
            return ""

    @staticmethod
    def _exact_doi_key(items: list[dict[str, Any]], doi: str) -> str:
        normalized_doi = doi.strip().lower()
        for item in items:
            data = item.get("data", {})
            if str(data.get("DOI") or "").strip().lower() == normalized_doi:
                return str(data.get("key") or item.get("key") or "")
        return ""

    async def find_pdf_attachment(self, parent_key: str) -> dict[str, str] | None:
        try:
            async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
                local = await client.get(
                    f"{self.local_base_url}/items/{parent_key}/children",
                    headers={"Zotero-API-Version": "3"},
                    params={"limit": 100},
                )
                local.raise_for_status()
            return self._pdf_attachment(local.json())
        except (httpx.HTTPError, ValueError, TypeError):
            pass
        library_id = await self._resolve_library_id()
        async with httpx.AsyncClient(timeout=25, trust_env=False) as client:
            response = await client.get(
                self._url(f"items/{parent_key}/children", library_id),
                headers=self._headers(),
                params={"limit": 100, "format": "json"},
            )
            response.raise_for_status()
        return self._pdf_attachment(response.json())

    @staticmethod
    def _pdf_attachment(children: list[dict[str, Any]]) -> dict[str, str] | None:
        for child in children:
            data = child.get("data", {})
            if data.get("itemType") == "attachment" and data.get("contentType") == "application/pdf":
                return {
                    "key": data.get("key", ""),
                    "link_mode": data.get("linkMode", ""),
                    "path": data.get("path", ""),
                }
        return None

    async def _ensure_collection(self) -> str:
        await self._ensure_writable()
        library_id = await self._resolve_library_id()
        async with httpx.AsyncClient(timeout=25, trust_env=False) as client:
            start = 0
            while True:
                response = await client.get(
                    self._url("collections", library_id),
                    headers=self._headers(),
                    params={"limit": 100, "start": start, "format": "json"},
                )
                response.raise_for_status()
                batch = response.json()
                for collection in batch:
                    if collection.get("data", {}).get("name") == self.settings.zotero_collection_name:
                        return collection["data"]["key"]
                if len(batch) < 100:
                    break
                start += 100
            created = await client.post(
                self._url("collections", library_id),
                headers=self._headers(),
                json=[{"name": self.settings.zotero_collection_name, "parentCollection": False}],
            )
            created.raise_for_status()
        successful = created.json().get("successful", {})
        if not successful:
            raise RuntimeError(f"无法创建 Zotero 分类：{created.text[:300]}")
        return next(iter(successful.values()))["key"]

    async def create_or_get_item(self, paper: Paper) -> str:
        existing = await self.find_by_doi(paper.doi)
        if existing:
            return existing
        await self._ensure_writable()
        collection_key = await self._ensure_collection()
        creators = []
        for name in paper.authors:
            parts = name.rsplit(" ", 1)
            if len(parts) == 2:
                creators.append({"creatorType": "author", "firstName": parts[0], "lastName": parts[1]})
            else:
                creators.append({"creatorType": "author", "name": name})
        item_type = TYPE_MAP.get(paper.work_type, "journalArticle")
        data: dict[str, Any] = {
            "itemType": item_type,
            "title": paper.title,
            "creators": creators,
            "abstractNote": paper.abstract,
            "date": str(paper.year or ""),
            "url": paper.url,
            "collections": [collection_key],
            "tags": [{"tag": "AI检索"}, {"tag": "自动下载"}],
        }
        if item_type in {"journalArticle", "conferencePaper"}:
            data["publicationTitle"] = paper.venue
        if paper.doi:
            data["DOI"] = paper.doi
        library_id = await self._resolve_library_id()
        async with httpx.AsyncClient(timeout=25, trust_env=False) as client:
            response = await client.post(self._url("items", library_id), headers=self._headers(), json=[data])
            response.raise_for_status()
        successful = response.json().get("successful", {})
        if not successful:
            raise RuntimeError(f"Zotero 创建条目失败：{response.text[:300]}")
        key = next(iter(successful.values()))["key"]
        if self._doi_index is not None and paper.doi:
            self._doi_index[paper.doi.strip().lower()] = key
        return key

    async def attach_linked_file(self, parent_key: str, file_path: str, title: str) -> str:
        await self._ensure_writable()
        existing_pdf = await self.find_pdf_attachment(parent_key)
        if existing_pdf:
            return existing_pdf["key"]
        normalized_path = os.path.normcase(os.path.abspath(file_path))
        library_id = await self._resolve_library_id()
        async with httpx.AsyncClient(timeout=25, trust_env=False) as client:
            existing = await client.get(
                self._url(f"items/{parent_key}/children", library_id),
                headers=self._headers(),
                params={"limit": 100, "format": "json"},
            )
            existing.raise_for_status()
        for child in existing.json():
            data = child.get("data", {})
            child_path = data.get("path", "")
            if data.get("linkMode") == "linked_file" and child_path:
                if os.path.normcase(os.path.abspath(child_path)) == normalized_path:
                    return data.get("key", "")
        payload = [{
            "itemType": "attachment",
            "parentItem": parent_key,
            "linkMode": "linked_file",
            "title": title,
            "contentType": "application/pdf",
            "path": file_path,
            "tags": [{"tag": "本地链接附件"}],
        }]
        async with httpx.AsyncClient(timeout=25, trust_env=False) as client:
            response = await client.post(self._url("items", library_id), headers=self._headers(), json=payload)
            response.raise_for_status()
        successful = response.json().get("successful", {})
        if not successful:
            raise RuntimeError(f"Zotero 创建链接附件失败：{response.text[:300]}")
        return next(iter(successful.values()))["key"]
