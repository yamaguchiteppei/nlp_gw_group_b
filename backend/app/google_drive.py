"""Read-only Drive access, restricted to the configured laboratory folder."""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fastapi import HTTPException
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as AuthRequest
from google.oauth2 import service_account

from app.limits import MAX_FILE_SIZE

FOLDER = "application/vnd.google-apps.folder"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
CREDENTIALS_LOCK = Lock()


@lru_cache(maxsize=4)
def service_credentials(path: str, modified: int):
    return service_account.Credentials.from_service_account_file(
        path, scopes=[DRIVE_SCOPE],
    )


def validate_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
        raise HTTPException(400, "Invalid Drive ID")
    return value


def check_file_size(size: int, max_bytes: int) -> None:
    if size <= min(MAX_FILE_SIZE, max_bytes):
        return
    detail = (
        f"1ファイルの上限（{MAX_FILE_SIZE // (1024 * 1024)} MiB）を超えています。"
        if max_bytes >= MAX_FILE_SIZE else
        "一括取り込みの残容量を超えています。次の取り込みで再試行します。"
    )
    raise HTTPException(400, detail)


class DriveClient:
    def __init__(self):
        self.root = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "")
        credentials_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
        if not self.root or not credentials_path:
            raise HTTPException(503, "Google Driveのサービスアカウントが未設定です。")
        validate_id(self.root)
        try:
            path = Path(credentials_path)
            with CREDENTIALS_LOCK:
                credentials = service_credentials(str(path), path.stat().st_mtime_ns)
                if not credentials.valid:
                    credentials.refresh(AuthRequest())
                self.token = credentials.token
        except (GoogleAuthError, OSError, ValueError, TypeError):
            # Never return credential contents or upstream authentication errors.
            raise HTTPException(
                503, "サービスアカウントの認証JSON・Drive権限を確認してください。"
            ) from None

    @staticmethod
    def request(
        request: Request, *, media: bool = False, max_bytes: int = MAX_FILE_SIZE,
    ):
        try:
            with urlopen(request, timeout=60) as response:
                content = response.read(
                    min(MAX_FILE_SIZE, max_bytes) + 1 if media else 2 * 1024 * 1024
                )
            if media:
                check_file_size(len(content), max_bytes)
                return content
            return json.loads(content)
        except HTTPError as exc:
            status = {401: 503, 403: 403, 404: 404, 429: 503}.get(exc.code, 502)
            raise HTTPException(
                status, "Google Driveの認証・権限または接続を確認してください。"
            ) from exc
        except (URLError, TimeoutError, ValueError, OSError) as exc:
            raise HTTPException(
                502, "Google Driveに接続できませんでした。再試行してください。"
            ) from exc

    def get(
        self, path: str, params: dict, *, media: bool = False,
        max_bytes: int = MAX_FILE_SIZE,
    ):
        url = "https://www.googleapis.com/drive/v3/files" + path
        request = Request(url + "?" + urlencode(params | {"supportsAllDrives": "true"}),
                          headers={"Authorization": f"Bearer {self.token}"})
        return self.request(request, media=media, max_bytes=max_bytes)

    def metadata(self, file_id: str) -> dict:
        item = self.get("/" + validate_id(file_id), {
            "fields": "id,name,mimeType,parents,size,trashed,driveId,version",
        })
        if item.get("trashed"):
            raise HTTPException(404, "Drive file not found")
        return item

    def ancestry(self, item: dict) -> list[dict]:
        """Return root-to-item path, rejecting shortcuts and outside-root items."""
        chain = [item]
        seen = {item["id"]}
        while chain[-1]["id"] != self.root:
            parents = chain[-1].get("parents", [])
            if not parents or parents[0] in seen or len(chain) >= 100:
                raise HTTPException(
                    403, "研究室の指定フォルダ内の資料を選択してください。"
                )
            seen.add(parents[0])
            parent = self.metadata(parents[0])
            if parent["mimeType"] != FOLDER:
                raise HTTPException(403, "Invalid parent folder")
            chain.append(parent)
        return list(reversed(chain))

    def list_files(self, folder_id: str | None, page_token: str | None) -> dict:
        folder = self.metadata(folder_id or self.root)
        path = self.ancestry(folder)
        if folder["mimeType"] != FOLDER:
            raise HTTPException(400, "フォルダを選択してください。")
        params = {
            "q": f"'{folder['id']}' in parents and trashed = false",
            "fields": "nextPageToken,files(id,name,mimeType,size)",
            "pageSize": 100,
            "orderBy": "folder,name_natural",
            "includeItemsFromAllDrives": "true",
        }
        if folder.get("driveId"):
            params.update(corpora="drive", driveId=folder["driveId"])
        if page_token:
            params["pageToken"] = page_token
        result = self.get("", params)
        return {
            "path": [{"id": node["id"], "name": node["name"]} for node in path],
            "items": [item for item in result.get("files", []) if
                      item["mimeType"] == FOLDER or (
                          not item["mimeType"].startswith(
                              "application/vnd.google-apps."
                          )
                          and Path(item["name"]).suffix.lower() in {".pdf", ".pptx"}
                      )],
            "nextPageToken": result.get("nextPageToken"),
        }

    def download(
        self, file_id: str, *, max_bytes: int = MAX_FILE_SIZE,
    ) -> tuple[dict, list[dict], bytes]:
        item = self.metadata(file_id)
        path = self.ancestry(item)
        if (item["mimeType"].startswith("application/vnd.google-apps.")
                or Path(item["name"]).suffix.lower() not in {".pdf", ".pptx"}):
            raise HTTPException(400, "PDFまたはPPTXを選択してください。")
        check_file_size(int(item.get("size", 0)), max_bytes)
        content = self.get(
            "/" + validate_id(file_id), {"alt": "media"},
            media=True, max_bytes=max_bytes,
        )
        return item, [{"id": node["id"], "name": node["name"]}
                      for node in path[:-1]], content
