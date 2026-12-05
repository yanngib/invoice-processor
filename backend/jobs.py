"""In-memory job registry with a bounded worker pool, per-job temp directories, replayable
progress events and expiry. Jobs are lost on restart by design (MVP)."""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .agent import Agent
from .config import Settings
from .schemas import FileResult, Issue
from .tools.extraction import VisionProvider

log = logging.getLogger(__name__)

TERMINAL = {"completed", "needs_review", "failed"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    id: str
    filename: str
    workdir: Path
    status: str = "queued"
    stage: str = "queued"
    created_at: str = field(default_factory=now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    finished_mono: float | None = None
    error: str | None = None
    result: FileResult | None = None
    events: list[dict] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = field(default_factory=set)

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL

    @property
    def pdf_path(self) -> Path:
        return self.workdir / "input.pdf"

    def info(self) -> dict:
        return {
            "job_id": self.id,
            "filename": self.filename,
            "status": self.status,
            "stage": self.stage,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
        }

    def add_event(self, stage: str, severity: str, message: str, **extra) -> dict:
        with self.lock:
            ev = {"seq": len(self.events) + 1, "time": now_iso(), "stage": stage, "severity": severity, "message": message}
            ev.update({k: v for k, v in extra.items() if v is not None})
            self.events.append(ev)
            if stage not in ("completed", "needs_review", "failed"):
                self.stage = stage
            waiters = list(self.waiters)
        for loop, event in waiters:
            loop.call_soon_threadsafe(event.set)
        return ev


class JobRegistry:
    def __init__(self, settings: Settings, provider_factory: Callable[[], VisionProvider]):
        self.settings = settings
        self.provider_factory = provider_factory
        self.jobs: dict[str, Job] = {}
        self.pool = ThreadPoolExecutor(max_workers=settings.max_concurrent_jobs, thread_name_prefix="job")
        self.root = Path(tempfile.mkdtemp(prefix="invoice-workbench-"))

    def create(self, filename: str) -> Job:
        jid = uuid.uuid4().hex
        workdir = self.root / jid  # generated name; the user's filename is never used on disk
        workdir.mkdir(parents=True)
        job = Job(id=jid, filename=filename, workdir=workdir)
        self.jobs[jid] = job
        return job

    def discard(self, job: Job) -> None:
        self.jobs.pop(job.id, None)
        shutil.rmtree(job.workdir, ignore_errors=True)

    def submit(self, job: Job) -> None:
        job.add_event("queued", "info", "Queued")
        self.pool.submit(self._run, job)

    def _run(self, job: Job) -> None:
        job.started_at = now_iso()
        job.status = "running"
        try:
            agent = Agent(self.provider_factory(), self.settings, job.add_event)
            result = agent.run(job.pdf_path, job.filename, job.workdir / "images")
            job.result = FileResult.model_validate(result.model_dump())  # final schema check
            job.status = {"valid": "completed", "needs_review": "needs_review", "failed": "failed"}[result.status]
            if result.status == "failed":
                job.error = next((i.message for i in result.issues if i.severity == "error"), None) or "No usable invoice could be extracted"
        except Exception as exc:  # explicit processing error, still a schema-valid result
            log.exception("job %s failed", job.id)
            job.status = "failed"
            job.error = getattr(exc, "args", ["Processing failed"])[0] if exc.__class__.__name__ in ("ProviderError", "PdfRejected") else "Processing failed unexpectedly"
            job.result = FileResult(
                source_file=job.filename, page_count=0, status="failed", invoice_count=0, invoices=[],
                issues=[Issue(code="PROCESSING_ERROR", severity="error", message=job.error)],
            )
        finally:
            job.finished_at = now_iso()
            job.finished_mono = time.monotonic()
            # Images are no longer needed once the result exists.
            shutil.rmtree(job.workdir / "images", ignore_errors=True)
            sev = {"completed": "info", "needs_review": "warning"}.get(job.status, "error")
            label = {"completed": "Completed: valid", "needs_review": "Completed: needs review"}.get(job.status, f"Failed: {job.error}")
            job.add_event(job.status, sev, label, terminal=True)

    def expire(self) -> int:
        cutoff = time.monotonic() - self.settings.retention_minutes * 60
        old = [j for j in self.jobs.values() if j.terminal and j.finished_mono and j.finished_mono < cutoff]
        for j in old:
            self.discard(j)
        return len(old)

    def shutdown(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
        shutil.rmtree(self.root, ignore_errors=True)
