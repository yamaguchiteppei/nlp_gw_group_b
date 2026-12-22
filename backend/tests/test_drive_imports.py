import concurrent.futures
import uuid

import pytest
from fastapi import BackgroundTasks, HTTPException
from fastapi.testclient import TestClient

from app import drive_imports as imports
from app import slide_library_api as library
from app.google_drive import FOLDER
from app.importer import ExtractedPage
from app.main import app


@pytest.fixture
def batch(tmp_path, monkeypatch):
    for key, value in {
        "DATA_DIR": tmp_path, "UPLOAD_DIR": tmp_path / "uploads",
        "PREVIEW_DIR": tmp_path / "previews",
        "METADATA_FILE": tmp_path / "documents.json",
        "PAGE_METADATA_FILE": tmp_path / "pages.json", "PAGES": {},
    }.items():
        monkeypatch.setattr(library, key, value)
    calls = {"download": [], "list": []}

    class FakeDrive:
        def metadata(self, file_id):
            if file_id == "outside":
                raise HTTPException(403, "Outside laboratory")
            return {"id": file_id, "mimeType": FOLDER}

        def ancestry(self, item):
            return [item]

        def list_files(self, folder_id, token):
            calls["list"].append((folder_id, token))
            if folder_id == "lab" and token is None:
                return {"items": [
                    {"id": "sub", "name": "読み会", "mimeType": FOLDER},
                    {"id": "pdf", "name": "研究.pdf", "mimeType": "application/pdf"},
                ], "nextPageToken": "next"}
            if folder_id == "lab":
                assert token == "next"
                return {"items": [
                    {"id": "pptx", "name": "提案.pptx", "mimeType": "application/zip"},
                    {"id": "pdf", "name": "研究.pdf", "mimeType": "application/pdf"},
                ], "nextPageToken": None}
            assert folder_id == "sub"
            return {"items": [
                {"id": "bad", "name": "壊れた.pdf", "mimeType": "application/pdf"},
                {"id": "last", "name": "最後.pdf", "mimeType": "application/pdf"},
            ], "nextPageToken": None}

        def download(self, file_id, **kwargs):
            calls["download"].append(file_id)
            folders = [{"id": "lab", "name": "研究室"}]
            if file_id in {"last", "bad"}:
                folders.append({"id": "sub", "name": "読み会"})
            extension = "pptx" if file_id == "pptx" else "pdf"
            return (
                {"id": file_id, "name": f"{file_id}.{extension}", "version": "1"},
                folders, b"PK-test" if extension == "pptx" else b"%PDF-test",
            )

    def extract(source, source_format, workspace):
        document = next(doc for doc in library.read_documents().values()
                        if doc["savedPath"] == str(source))
        if document["fileName"] == "bad.pdf":
            from app.importer import ImportFailure
            raise ImportFailure("壊れた資料")
        image = workspace / "page.png"
        image.write_bytes(b"\x89PNG-test")
        return [ExtractedPage(1, "研究背景", "概要", image)], "研究背景", None

    monkeypatch.setattr(imports, "DriveClient", FakeDrive)
    monkeypatch.setattr(library, "extract_pages", extract)
    return TestClient(app), calls


def start(client, **overrides):
    return client.post("/api/imports/google-drive", json={
        "folderId": "lab", "requestId": str(uuid.uuid4()), **overrides,
    })


def test_recursive_paginated_import_and_partial_failure(batch):
    client, calls = batch
    response = start(client)
    assert response.status_code == 202
    assert response.json()["status"] == "pending"
    job = client.get(f"/api/imports/{response.json()['id']}").json()
    assert job["status"] == "completed"
    assert (job["total"], job["completed"], job["skipped"], job["failed"]) == (
        4, 3, 0, 1,
    )
    assert calls["list"] == [("lab", None), ("lab", "next"), ("sub", None)]
    assert calls["download"] == ["pdf", "pptx", "bad", "last"]
    assert job["items"][2]["error"] == "壊れた資料"
    assert len(library.read_documents()) == 4
    assert client.get("/api/pages").json()["total"] == 3
    documents = library.read_documents()
    last = next(doc for doc in documents.values() if doc["fileName"] == "last.pdf")
    assert last["folderPath"] == ["研究室", "読み会"]


def test_repeat_skips_ready_and_retries_failed_with_same_document_id(
    batch, monkeypatch,
):
    client, calls = batch
    first = start(client).json()
    previous = client.get(f"/api/imports/{first['id']}").json()
    failed_id = previous["items"][2]["documentId"]
    calls["download"].clear()

    def succeed(document_id):
        library.set_document_result(document_id, "ready", page_count=1)

    monkeypatch.setattr(library, "process_document", succeed)
    second = start(client).json()
    job = client.get(f"/api/imports/{second['id']}").json()
    assert (job["completed"], job["skipped"], job["failed"]) == (1, 3, 0)
    assert job["items"][2]["documentId"] == failed_id
    assert calls["download"] == ["bad"]
    assert len(library.read_documents()) == 4


def test_excluding_subfolders(batch):
    client, calls = batch
    response = start(client, includeSubfolders=False)
    job = client.get(f"/api/imports/{response.json()['id']}").json()
    assert (job["total"], job["completed"], job["failed"]) == (2, 2, 0)
    assert ("sub", None) not in calls["list"]


def test_replayed_request_and_conflict(batch):
    client, calls = batch
    request_id = str(uuid.uuid4())
    first = start(client, requestId=request_id).json()
    calls["download"].clear()
    replay = start(client, requestId=request_id)
    assert replay.json()["id"] == first["id"]
    assert not calls["download"]
    conflict = start(client, requestId=request_id, includeSubfolders=False)
    assert conflict.status_code == 409


def test_single_active_job_and_recovery(batch, monkeypatch):
    client, calls = batch
    runner = imports.run_import
    monkeypatch.setattr(imports, "run_import", lambda _: None)
    response = start(client, includeSubfolders=False)
    assert response.status_code == 202
    assert start(client).status_code == 409
    assert not calls["download"]
    monkeypatch.setattr(imports, "run_import", runner)
    imports.resume_imports()
    job = client.get(f"/api/imports/{response.json()['id']}").json()
    assert job["status"] == "completed"
    assert job["completed"] == 2


def test_recovery_after_document_finished_before_job_checkpoint(batch):
    client, calls = batch
    response = start(client, includeSubfolders=False).json()
    job = imports.read_jobs()[response["id"]]
    job["status"] = "running"
    job["phase"] = "importing"
    job["items"][0]["status"] = "pending"
    imports.save_job(job)
    calls["download"].clear()
    imports.resume_imports()
    recovered = imports.read_jobs()[job["id"]]
    assert recovered["items"][0]["status"] == "completed"
    assert not calls["download"]


def test_file_limit_fails_before_any_download(batch, monkeypatch):
    client, calls = batch
    monkeypatch.setattr(imports, "MAX_FILES", 1)
    response = start(client).json()
    job = client.get(f"/api/imports/{response['id']}").json()
    assert job["status"] == "failed"
    assert not calls["download"]
    assert not library.read_documents()


def test_download_budget_reports_failures(batch, monkeypatch):
    client, calls = batch
    monkeypatch.setattr(imports, "MAX_DOWNLOAD_BYTES", len(b"%PDF-test"))
    response = start(client, includeSubfolders=False).json()
    job = client.get(f"/api/imports/{response['id']}").json()
    assert (job["completed"], job["failed"]) == (1, 1)
    assert "1 GiB" in job["items"][1]["error"]
    assert len(library.read_documents()) == 1


def test_forbidden_folder_and_missing_job(batch):
    client, _ = batch
    assert start(client, folderId="outside").status_code == 403
    assert client.get(f"/api/imports/{uuid.uuid4()}").status_code == 404
    assert not imports.read_jobs()


def test_concurrent_document_registration_deduplicates_drive_id(batch):
    _, _calls = batch

    def register(_):
        return library.store_document(
            BackgroundTasks(), b"%PDF-test", "test.pdf", "test", [], [], None,
            origin={"kind": "google_drive", "driveFileId": "same"},
        ).id

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        document_ids = list(pool.map(register, range(8)))
    assert len(set(document_ids)) == 1
    assert len(library.read_documents()) == 1


def test_folder_limit(batch, monkeypatch):
    client, calls = batch
    monkeypatch.setattr(imports, "MAX_FOLDERS", 1)
    response = start(client).json()
    assert imports.read_jobs()[response["id"]]["status"] == "failed"
    assert not calls["download"]


def test_empty_folder_finishes_successfully(batch, monkeypatch):
    client, calls = batch
    monkeypatch.setattr(imports.DriveClient, "list_files", lambda *a: {
        "items": [], "nextPageToken": None,
    })
    response = start(client).json()
    job = imports.public_job(imports.read_jobs()[response["id"]])
    assert job["status"] == "completed"
    assert job["total"] == job["completed"] == job["failed"] == 0
    assert not calls["download"]


def test_scan_failure_is_reported_without_importing_partial_results(batch, monkeypatch):
    client, calls = batch
    listing = imports.DriveClient.list_files

    def fail_later(self, folder_id, token):
        if token:
            raise HTTPException(503, "接続できませんでした")
        return listing(self, folder_id, token)

    monkeypatch.setattr(imports.DriveClient, "list_files", fail_later)
    response = start(client).json()
    job = client.get(f"/api/imports/{response['id']}").json()
    assert job["status"] == "failed"
    assert job["error"] == "接続できませんでした"
    assert not calls["download"]


def test_failed_download_does_not_stop_next_file(batch, monkeypatch):
    client, _ = batch
    download = imports.DriveClient.download

    def fail_one(self, file_id, **kwargs):
        if file_id == "pdf":
            raise HTTPException(403, "読み取り権限がありません")
        return download(self, file_id, **kwargs)

    monkeypatch.setattr(imports.DriveClient, "download", fail_one)
    response = start(client, includeSubfolders=False).json()
    job = client.get(f"/api/imports/{response['id']}").json()
    assert (job["completed"], job["failed"]) == (1, 1)
    assert job["items"][0]["documentId"] is None
    assert job["items"][0]["error"] == "読み取り権限がありません"


def test_concurrent_processing_runs_converter_once(batch, monkeypatch):
    _, _calls = batch
    accepted = library.store_document(
        BackgroundTasks(), b"%PDF-test", "test.pdf", "test", [], [], None,
    )
    processed = []

    def process(document_id):
        processed.append(document_id)
        library.set_document_result(document_id, "ready", page_count=1)

    monkeypatch.setattr(library, "_process_document", process)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(library.process_document, [accepted.id] * 8))
    assert processed == [accepted.id]


def test_automatic_import_recurses_and_deduplicates(batch, monkeypatch):
    client, calls = batch
    monkeypatch.setenv("GOOGLE_DRIVE_FOLDER_ID", "lab")
    imports.run_automatic_import()
    first_ids = set(library.read_documents())
    assert len(first_ids) == 4
    calls["download"].clear()
    imports.run_automatic_import()
    assert set(library.read_documents()) == first_ids
    assert calls["download"] == ["bad"]
    latest = client.get("/api/imports/google-drive/latest").json()
    assert latest["includeSubfolders"] is True
    assert latest["skipped"] == 3
    assert latest["failed"] == 1


def test_automatic_import_skips_active_job(batch, monkeypatch):
    client, calls = batch
    monkeypatch.setenv("GOOGLE_DRIVE_FOLDER_ID", "lab")
    monkeypatch.setattr(imports, "run_import", lambda _: None)
    start(client)
    imports.run_automatic_import()
    assert len(imports.read_jobs()) == 1
    assert not calls["download"]


def test_latest_import_only_returns_configured_root(batch, monkeypatch):
    client, _ = batch
    start(client, includeSubfolders=False)
    monkeypatch.setenv("GOOGLE_DRIVE_FOLDER_ID", "other")
    assert client.get("/api/imports/google-drive/latest").json() is None
