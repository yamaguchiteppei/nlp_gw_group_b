import io
import uuid
from urllib.error import HTTPError, URLError

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import google_drive, slide_library_api
from app.google_drive import FOLDER, DriveClient
from app.main import app


@pytest.fixture
def drive(monkeypatch):
    client = DriveClient.__new__(DriveClient)
    client.root = "lab"
    client.token = "test-token"
    return client


def test_missing_configuration(monkeypatch):
    monkeypatch.delenv("GOOGLE_DRIVE_FOLDER_ID", raising=False)
    assert TestClient(app).get("/api/drive/files").status_code == 503


def test_nested_listing_and_pagination(drive, monkeypatch):
    nodes = {
        "lab": {"id": "lab", "name": "研究室", "mimeType": FOLDER},
        "meeting": {"id": "meeting", "name": "読み会", "mimeType": FOLDER,
                    "parents": ["lab"], "driveId": "shared"},
    }
    monkeypatch.setattr(drive, "metadata", nodes.__getitem__)
    calls = []

    def get(path, params):
        calls.append(params)
        return {"nextPageToken": "next", "files": [
            {"id": "sub", "name": "2026", "mimeType": FOLDER},
            {"id": "pdf", "name": "資料.PDF", "mimeType": "application/pdf"},
            {"id": "pptx", "name": "資料.pptx", "mimeType": "application/zip"},
            {"id": "txt", "name": "notes.txt", "mimeType": "text/plain"},
            {"id": "link", "name": "link.pdf",
             "mimeType": "application/vnd.google-apps.shortcut"},
        ]}

    monkeypatch.setattr(drive, "get", get)
    result = drive.list_files("meeting", "previous")
    assert [item["id"] for item in result["items"]] == ["sub", "pdf", "pptx"]
    assert [item["name"] for item in result["path"]] == ["研究室", "読み会"]
    assert result["nextPageToken"] == "next"
    assert calls[0]["pageToken"] == "previous"
    assert calls[0]["driveId"] == "shared"


@pytest.mark.parametrize("parents", [[], ["outside"]])
def test_outside_root_rejected(drive, monkeypatch, parents):
    monkeypatch.setattr(drive, "metadata", lambda _: {
        "id": "outside", "mimeType": FOLDER, "parents": []
    })
    with pytest.raises(HTTPException) as error:
        drive.ancestry({"id": "file", "parents": parents})
    assert error.value.status_code == 403


def test_download_size_limit(drive, monkeypatch):
    monkeypatch.setattr(drive, "metadata", lambda _: {
        "id": "pdf", "name": "file.pdf", "mimeType": "application/pdf",
        "parents": ["lab"], "size": str(google_drive.MAX_FILE_SIZE + 1),
    })
    monkeypatch.setattr(drive, "ancestry", lambda _: [])
    with pytest.raises(HTTPException) as error:
        drive.download("pdf")
    assert error.value.status_code == 400


def test_download_stream_limit(monkeypatch):
    monkeypatch.setattr(google_drive, "MAX_FILE_SIZE", 5)
    monkeypatch.setattr(google_drive, "urlopen", lambda *a, **kw: io.BytesIO(b"123456"))
    with pytest.raises(HTTPException) as error:
        DriveClient.request(None, media=True)
    assert error.value.status_code == 400


@pytest.mark.parametrize("upstream, status", [
    (HTTPError("url", 403, "Forbidden", {}, None), 403),
    (HTTPError("url", 401, "Unauthorized", {}, None), 503),
    (URLError("offline"), 502),
])
def test_upstream_errors(monkeypatch, upstream, status):
    def fail(*args, **kwargs):
        raise upstream

    monkeypatch.setattr(google_drive, "urlopen", fail)
    with pytest.raises(HTTPException) as error:
        DriveClient.request(None)
    assert error.value.status_code == status


@pytest.mark.parametrize("extension, content", [
    ("pdf", b"%PDF-test"), ("pptx", b"PK-test"),
])
def test_import_persists_source_and_reuses_request_id(
    tmp_path, monkeypatch, extension, content,
):
    for key, value in {
        "DATA_DIR": tmp_path, "UPLOAD_DIR": tmp_path / "uploads",
        "METADATA_FILE": tmp_path / "documents.json",
    }.items():
        monkeypatch.setattr(slide_library_api, key, value)
    processed = []
    monkeypatch.setattr(slide_library_api, "process_document", processed.append)
    folders = [{"id": "lab", "name": "研究室"}, {"id": "sub", "name": "読み会"}]

    class FakeDrive:
        def download(self, file_id):
            assert file_id == "source"
            return ({"id": file_id, "name": f"資料.{extension}", "version": "1"},
                    folders, content)

    monkeypatch.setattr(slide_library_api, "DriveClient", FakeDrive)
    client = TestClient(app)
    payload = {"fileId": "source", "requestId": str(uuid.uuid4()), "title": "資料"}
    response = client.post("/api/drive/documents", json=payload)
    assert response.status_code == 202
    document_id = response.json()["id"]
    stored = slide_library_api.read_documents()[document_id]
    assert stored["folderPath"] == ["研究室", "読み会"]
    assert stored["origin"]["driveFileId"] == "source"
    assert stored["origin"]["driveFolders"] == folders
    assert stored["authors"] == []
    assert (tmp_path / "uploads" / f"{document_id}.{extension}").read_bytes() == content
    assert client.post("/api/drive/documents", json=payload).json()["id"] == document_id
    assert processed == [document_id]
    payload["title"] = "変更"
    assert client.post("/api/drive/documents", json=payload).status_code == 409


def test_service_account_scope_refresh_and_cache(tmp_path, monkeypatch):
    key = tmp_path / "credentials.json"
    key.write_text("test-only-placeholder")
    monkeypatch.setenv("GOOGLE_DRIVE_FOLDER_ID", "lab")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(key))
    calls = []

    class Credentials:
        valid = False
        token = None

        def refresh(self, request):
            calls.append("refresh")
            self.valid = True
            self.token = "private-test-token"

    def load(path, *, scopes):
        assert path == str(key)
        assert scopes == ["https://www.googleapis.com/auth/drive.readonly"]
        calls.append("load")
        return Credentials()

    monkeypatch.setattr(
        google_drive.service_account.Credentials, "from_service_account_file", load,
    )
    assert DriveClient().token == "private-test-token"
    assert DriveClient().token == "private-test-token"
    assert calls == ["load", "refresh"]


@pytest.mark.parametrize("failure", [
    ValueError("secret-content"), google_drive.GoogleAuthError("secret-content"),
])
def test_service_account_error_does_not_expose_credentials(
    tmp_path, monkeypatch, failure,
):
    key = tmp_path / "credentials.json"
    key.write_text("test-only-placeholder")
    monkeypatch.setenv("GOOGLE_DRIVE_FOLDER_ID", "lab")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(key))

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(google_drive, "service_credentials", fail)
    response = TestClient(app).get("/api/drive/files")
    assert response.status_code == 503
    assert "secret-content" not in response.text
    assert str(key) not in response.text



def test_drive_import_runs_page_pipeline(tmp_path, monkeypatch):
    from app.importer import ExtractedPage

    for key, value in {
        "DATA_DIR": tmp_path, "UPLOAD_DIR": tmp_path / "uploads",
        "METADATA_FILE": tmp_path / "documents.json",
        "PREVIEW_DIR": tmp_path / "previews",
        "PAGE_METADATA_FILE": tmp_path / "pages.json", "PAGES": {},
    }.items():
        monkeypatch.setattr(slide_library_api, key, value)

    class FakeDrive:
        def download(self, file_id):
            return (
                {"id": file_id, "name": "研究.pdf", "version": "2"},
                [{"id": "lab", "name": "研究室"}], b"%PDF-test",
            )

    def extract(source, source_format, workspace):
        assert source.read_bytes() == b"%PDF-test"
        assert source_format == "pdf"
        image = workspace / "page.png"
        image.write_bytes(b"\x89PNG-test")
        return [ExtractedPage(1, "研究背景", "概要", image)], "研究背景", None

    monkeypatch.setattr(slide_library_api, "DriveClient", FakeDrive)
    monkeypatch.setattr(slide_library_api, "extract_pages", extract)
    client = TestClient(app)
    response = client.post("/api/drive/documents", json={
        "fileId": "source", "title": "研究", "requestId": str(uuid.uuid4()),
    })
    assert response.status_code == 202
    document_id = response.json()["id"]
    assert client.get(f"/api/documents/{document_id}").json()["status"] == "ready"
    pages = client.get(f"/api/documents/{document_id}/pages").json()["items"]
    assert pages[0]["heading"] == "研究背景"
    assert pages[0]["document"]["folderPath"] == ["研究室"]
    assert client.get(pages[0]["previewUrl"]).content == b"\x89PNG-test"
    source = client.get(f"/api/documents/{document_id}/source")
    assert source.content == b"%PDF-test"


def test_download_honors_remaining_batch_budget(monkeypatch):
    reads = []

    class Response(io.BytesIO):
        def read(self, size):
            reads.append(size)
            return super().read(size)

    monkeypatch.setattr(google_drive, "urlopen", lambda *a, **kw: Response(b"123456"))
    with pytest.raises(HTTPException) as error:
        DriveClient.request(None, media=True, max_bytes=3)
    assert error.value.status_code == 400
    assert reads == [4]


@pytest.mark.parametrize("size_mib", [51.7, 62.16, 105.28])
def test_previously_oversized_drive_pptx_can_be_downloaded(
    drive, monkeypatch, size_mib,
):
    item = {
        "id": "pptx", "name": "source.pptx", "mimeType": "application/zip",
        "parents": ["lab"], "size": str(int(size_mib * 1024 * 1024)),
    }
    monkeypatch.setattr(drive, "metadata", lambda _: item)
    monkeypatch.setattr(drive, "ancestry", lambda _: [
        {"id": "lab", "name": "研究室"}, item,
    ])
    monkeypatch.setattr(drive, "get", lambda *a, **kw: b"PK-test")
    metadata, folders, content = drive.download("pptx")
    assert metadata == item
    assert folders == [{"id": "lab", "name": "研究室"}]
    assert content == b"PK-test"


def test_drive_file_limit_and_batch_budget_have_distinct_errors():
    from app.limits import MAX_FILE_SIZE

    with pytest.raises(HTTPException) as too_large:
        google_drive.check_file_size(MAX_FILE_SIZE + 1, MAX_FILE_SIZE * 2)
    assert "200 MiB" in too_large.value.detail
    with pytest.raises(HTTPException) as budget_exceeded:
        google_drive.check_file_size(10, 9)
    assert "一括取り込みの残容量" in budget_exceeded.value.detail
    google_drive.check_file_size(MAX_FILE_SIZE, MAX_FILE_SIZE)
