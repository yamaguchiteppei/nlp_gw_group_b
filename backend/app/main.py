import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from app.drive_imports import resume_imports, run_automatic_import
from app.drive_imports import router as drive_import_router
from app.slide_library_api import process_document, read_documents
from app.slide_library_api import router as slide_library_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async def resume_pending() -> None:
        try:
            pending = [
                document_id for document_id, document in read_documents().items()
                if document.get("status") == "pending"
            ]
            for document_id in pending:
                await asyncio.to_thread(process_document, document_id)
            await asyncio.to_thread(resume_imports)
        except Exception:
            logger.exception("Failed to resume pending imports")
        if os.environ.get("GOOGLE_DRIVE_AUTO_IMPORT", "false").lower() != "true":
            return
        try:
            interval = max(60, int(os.environ.get(
                "GOOGLE_DRIVE_IMPORT_INTERVAL_SECONDS", "300"
            )))
        except ValueError:
            interval = 300
        while True:
            try:
                await asyncio.to_thread(run_automatic_import)
            except Exception:
                # Authentication errors must not reveal keys or stop the API.
                logger.error("Automatic Drive import failed; check Drive configuration")
            await asyncio.sleep(interval)

    recovery = asyncio.create_task(resume_pending())
    try:
        yield
    finally:
        recovery.cancel()
        with suppress(asyncio.CancelledError):
            await recovery

app = FastAPI(
    title="Slide Library API",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    redoc_url=None,
    lifespan=lifespan,
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}

app.include_router(slide_library_router)

app.include_router(drive_import_router)
