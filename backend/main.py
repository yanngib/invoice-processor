"""FastAPI job API. Run: ``uvicorn backend.main:app --host 127.0.0.1 --port 8000``."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .config import Settings, get_settings
from .jobs import JobRegistry
from .tools.extraction import make_provider
from .tools.pdf import PdfRejected, validate_pdf

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(settings: Settings | None = None, provider_factory=None) -> FastAPI:
    settings = settings or get_settings()
    registry = JobRegistry(settings, provider_factory or (lambda: make_provider(settings)))

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        async def sweeper():
            while True:
                await asyncio.sleep(60)
                registry.expire()

        task = asyncio.create_task(sweeper())
        yield
        task.cancel()
        registry.shutdown()

    app = FastAPI(title="Invoice Processing Workbench", version="0.2", lifespan=lifespan)
    app.state.registry = registry
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["*"],
    )

    def get_job(job_id: str):
        job = registry.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "Unknown or expired job. Process the file again.")
        return job

    @app.get("/api/health")
    def health():
        return {"status": "ok", "provider": settings.provider, "model": settings.model}

    @app.get("/api/config")
    def config():
        return {
            "provider": settings.provider,
            "model": settings.model,
            "max_file_mb": settings.max_file_mb,
            "max_pages": settings.max_pages,
            "max_recovery_attempts": settings.max_recovery_attempts,
            "retention_minutes": settings.retention_minutes,
        }

    @app.post("/api/process", status_code=202)
    async def process(file: UploadFile = File(...)):
        limit = settings.max_file_mb * 1024 * 1024
        name = (file.filename or "document.pdf").replace("\\", "/").split("/")[-1][:200]
        job = registry.create(name)
        size = 0
        try:
            with open(job.pdf_path, "wb") as out:
                while chunk := await file.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(413, f"File is larger than {settings.max_file_mb} MB.")
                    out.write(chunk)
            if size == 0:
                raise HTTPException(400, "The file is empty.")
            try:
                await asyncio.to_thread(validate_pdf, job.pdf_path, settings.max_pages)
            except PdfRejected as exc:
                raise HTTPException(422, str(exc)) from exc
        except HTTPException:
            registry.discard(job)
            raise
        registry.submit(job)
        return {"job_id": job.id, "status": job.status}

    @app.get("/api/jobs/{job_id}")
    def job_status(job_id: str):
        return get_job(job_id).info()

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str, request: Request):
        job = get_job(job_id)
        try:
            last = int(request.headers.get("last-event-id") or request.query_params.get("after") or 0)
        except ValueError:
            last = 0

        async def stream():
            nonlocal last
            loop = asyncio.get_running_loop()
            wake = asyncio.Event()
            waiter = (loop, wake)
            job.waiters.add(waiter)
            try:
                yield "retry: 2000\n\n"
                while True:
                    wake.clear()
                    with job.lock:
                        pending = job.events[last:]
                    if not pending and job.terminal and job.events:
                        pending = [job.events[-1]]  # reconnect after the end: resend terminal event
                    for ev in pending:
                        last = max(last, ev["seq"])
                        yield f"id: {ev['seq']}\nevent: progress\ndata: {json.dumps(ev)}\n\n"
                        if ev.get("terminal"):
                            return
                    if await request.is_disconnected():
                        return
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                job.waiters.discard(waiter)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/jobs/{job_id}/result")
    def job_result(job_id: str):
        job = get_job(job_id)
        if not job.terminal or job.result is None:
            raise HTTPException(409, "Job is still running.")
        return Response(job.result.model_dump_json(indent=2), media_type="application/json; charset=utf-8")

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def delete_job(job_id: str):
        job = get_job(job_id)
        if not job.terminal:
            raise HTTPException(409, "Job is still running.")
        registry.discard(job)
        return Response(status_code=204)

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    return app


app = create_app()
