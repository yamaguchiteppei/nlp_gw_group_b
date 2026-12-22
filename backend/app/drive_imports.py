"""Persistent, sequential folder imports using the existing document pipeline."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from app import slide_library_api as library
from app.google_drive import FOLDER, DriveClient, validate_id

router = APIRouter(prefix="/api", tags=["Drive imports"])
logger = logging.getLogger(__name__)
MAX_FILES = 1000
MAX_FOLDERS = 1000
MAX_LIST_PAGES = 10000
MAX_DOWNLOAD_BYTES = 1024 * 1024 * 1024


def read_jobs() -> dict:
    path = library.DATA_DIR / "drive-imports.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_job(job: dict) -> None:
    with library.metadata_file_lock():
        jobs = read_jobs()
        jobs[job["id"]] = job
        library.write_json(library.DATA_DIR / "drive-imports.json", jobs)


def public_job(job: dict) -> dict:
    entries = job["items"]
    return {
        **{key: job[key] for key in (
            "id", "folderId", "includeSubfolders", "status", "phase", "error"
        )},
        "total": len(entries),
        "completed": sum(item["status"] == "completed" for item in entries),
        "skipped": sum(item["status"] == "skipped" for item in entries),
        "failed": sum(item["status"] == "failed" for item in entries),
        "items": entries,
    }


class ImportRequest(BaseModel):
    folderId: str = Field(pattern=r"^[A-Za-z0-9_-]{1,200}$")
    includeSubfolders: bool = True
    requestId: uuid.UUID = Field(default_factory=uuid.uuid4)


@router.post("/imports/google-drive", status_code=202)
def start_import(request: ImportRequest, background_tasks: BackgroundTasks):
    # Replays must succeed even if Drive is temporarily unavailable.
    with library.metadata_file_lock():
        jobs = read_jobs()
        existing = next((job for job in jobs.values() if
                         job["requestId"] == str(request.requestId)), None)
        if existing:
            if (existing["folderId"] != request.folderId or
                    existing["includeSubfolders"] != request.includeSubfolders):
                raise HTTPException(409, "requestId already used")
            return public_job(existing)
    drive = DriveClient()
    folder = drive.metadata(request.folderId)
    drive.ancestry(folder)
    if folder["mimeType"] != FOLDER:
        raise HTTPException(400, "フォルダを選択してください。")
    job = {
        "id": str(uuid.uuid4()), "requestId": str(request.requestId),
        "folderId": request.folderId,
        "includeSubfolders": request.includeSubfolders,
        "status": "pending", "phase": "scanning", "error": None,
        "items": [], "downloadBytes": 0,
    }
    with library.metadata_file_lock():
        jobs = read_jobs()
        # Recheck after the network call, within the same lock as creation.
        for current in jobs.values():
            if current["requestId"] == str(request.requestId):
                if (current["folderId"] != request.folderId or
                        current["includeSubfolders"] != request.includeSubfolders):
                    raise HTTPException(409, "requestId already used")
                return public_job(current)
            if current["status"] in {"pending", "running"}:
                raise HTTPException(409, "別の一括取り込みが実行中です。")
        jobs[job["id"]] = job
        library.write_json(library.DATA_DIR / "drive-imports.json", jobs)
    background_tasks.add_task(run_import, job["id"])
    return public_job(job)


@router.get("/imports/google-drive/latest")
def latest_import():
    root = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "")
    jobs = [job for job in read_jobs().values() if job["folderId"] == root]
    return public_job(jobs[-1]) if jobs else None


@router.get("/imports/{import_id}")
def get_import(import_id: uuid.UUID):
    job = read_jobs().get(str(import_id))
    if job is None:
        raise HTTPException(404, "Import not found")
    return public_job(job)


def discover(job: dict) -> list[dict]:
    folders = [job["folderId"]]
    visited = set()
    scheduled = {job["folderId"]}
    files = {}
    pages = 0
    while folders:
        folder_id = folders.pop()
        if folder_id in visited:
            continue
        visited.add(folder_id)
        if len(visited) > MAX_FOLDERS:
            raise HTTPException(400, f"フォルダは{MAX_FOLDERS}個以下にしてください。")
        token = None
        seen_tokens = set()
        while True:
            pages += 1
            if pages > MAX_LIST_PAGES:
                raise HTTPException(400, "Driveの一覧取得上限を超えました。")
            listing = DriveClient().list_files(folder_id, token)
            for item in listing["items"]:
                if item["mimeType"] == FOLDER:
                    if job["includeSubfolders"] and item["id"] not in scheduled:
                        scheduled.add(item["id"])
                        if len(scheduled) > MAX_FOLDERS:
                            raise HTTPException(
                                400, "対象フォルダ数が上限を超えました。"
                            )
                        folders.append(item["id"])
                else:
                    files[item["id"]] = {
                        "fileId": item["id"], "name": item["name"],
                        "status": "pending", "documentId": None, "error": None,
                    }
                    if len(files) > MAX_FILES:
                        raise HTTPException(
                            400, f"資料は{MAX_FILES}件以下にしてください。"
                        )
            token = listing["nextPageToken"]
            if not token:
                break
            if token in seen_tokens:
                raise HTTPException(502, "Driveのページ情報が重複しています。")
            seen_tokens.add(token)
    return list(files.values())


def import_item(job: dict, entry: dict) -> None:
    existing = next((doc for doc in library.read_documents().values() if
                     doc.get("origin", {}).get("driveFileId") == entry["fileId"]), None)
    if existing and existing["status"] == "ready":
        entry.update(
            status="completed" if (
                entry["documentId"] == existing["id"]
                or existing.get("origin", {}).get("driveImportId") == job["id"]
            ) else "skipped",
            documentId=existing["id"],
        )
        return
    if existing and existing["status"] == "pending":
        document_id = existing["id"]
    else:
        remaining = MAX_DOWNLOAD_BYTES - job["downloadBytes"]
        if remaining <= 0:
            raise HTTPException(400, "一括取り込みの容量上限（1 GiB）を超えました。")
        item, folders, content = DriveClient().download(
            entry["fileId"], max_bytes=remaining,
        )
        if job["downloadBytes"] + len(content) > MAX_DOWNLOAD_BYTES:
            raise HTTPException(400, "一括取り込みの容量上限（1 GiB）を超えました。")
        job["downloadBytes"] += len(content)
        # Persist the budget before saving so recovery cannot exceed the limit.
        save_job(job)
        accepted = library.store_document(
            BackgroundTasks(), content, item["name"], Path(item["name"]).stem,
            [], [folder["name"] for folder in folders], None,
            origin={"kind": "google_drive", "driveFileId": item["id"],
                    "driveVersion": item.get("version"), "driveFolders": folders,
                    "driveImportId": job["id"]},
        )
        document_id = accepted.id
    entry["documentId"] = document_id
    save_job(job)
    library.process_document(document_id)
    document = library.read_documents()[document_id]
    if document["status"] != "ready":
        raise HTTPException(
            400, document.get("error") or "資料を解析できませんでした。"
        )
    entry["status"] = "completed"


def run_import(import_id: str) -> None:
    validate_id(import_id)
    library.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with (library.DATA_DIR / ".drive-import-worker.lock").open("a+b") as lock_file:
        # Multiple API processes may recover the same persistent job.
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        job = read_jobs().get(import_id)
        if not job or job["status"] not in {"pending", "running"}:
            return
        try:
            job["status"] = "running"
            save_job(job)
            if job["phase"] == "scanning":
                job["items"] = discover(job)
                job["phase"] = "importing"
                save_job(job)
            for entry in job["items"]:
                if entry["status"] != "pending":
                    continue
                try:
                    import_item(job, entry)
                except Exception as exc:
                    logger.exception("Failed to import Drive file %s", entry["fileId"])
                    entry.update(status="failed", error=error_message(exc))
                save_job(job)
            job.update(status="completed", phase="finished")
        except Exception as exc:
            logger.exception("Failed to run Drive import %s", import_id)
            job.update(status="failed", error=error_message(exc))
        save_job(job)


def error_message(exc: Exception) -> str:
    if isinstance(exc, HTTPException) and isinstance(exc.detail, str):
        return exc.detail
    return "取り込みに失敗しました。サーバーのログを確認してください。"


def resume_imports() -> None:
    for job in read_jobs().values():
        if job["status"] in {"pending", "running"}:
            run_import(job["id"])


def run_automatic_import() -> None:
    """Start a recursive scan, sharing the manual API's atomic job reservation."""
    if any(job["status"] in {"pending", "running"} for job in read_jobs().values()):
        return
    root = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "")
    tasks = BackgroundTasks()
    try:
        job = start_import(ImportRequest(folderId=root), tasks)
    except HTTPException as exc:
        if exc.status_code == 409:
            return
        raise
    run_import(job["id"])
