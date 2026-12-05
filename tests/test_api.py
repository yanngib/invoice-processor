import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from conftest import FakeProvider, decision, extracted
from backend.main import create_app


class BlockingProvider(FakeProvider):
    def __init__(self, gate: threading.Event, **kw):
        super().__init__(**kw)
        self.gate = gate

    def identify(self, images):
        self.gate.wait(10)
        return super().identify(images)


def make_client(settings, provider_factory):
    return TestClient(create_app(settings, provider_factory))


def wait_terminal(client, job_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        info = client.get(f"/api/jobs/{job_id}").json()
        if info["status"] in ("completed", "needs_review", "failed"):
            return info
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def read_sse(client, job_id, last_id=None):
    headers = {"Last-Event-ID": str(last_id)} if last_id is not None else {}
    events = []
    with client.stream("GET", f"/api/jobs/{job_id}/events", headers=headers) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if line.startswith("data: "):
                ev = json.loads(line[6:])
                events.append(ev)
                if ev.get("terminal"):
                    break
    return events


def test_full_lifecycle(simple_pdf, settings):
    with make_client(settings, lambda: FakeProvider(extracts=[extracted()])) as c:
        r = c.post("/api/process", files={"file": ("invoice_001.pdf", simple_pdf.read_bytes(), "application/pdf")})
        assert r.status_code == 202
        job_id = r.json()["job_id"]
        events = read_sse(c, job_id)
        seqs = [e["seq"] for e in events]
        assert seqs == sorted(seqs) and seqs[0] == 1
        stages = [e["stage"] for e in events]
        assert stages[0] == "queued" and "extracting_images" in stages and stages[-1] == "completed"
        res = c.get(f"/api/jobs/{job_id}/result")
        assert res.status_code == 200
        body = res.json()
        assert body["schema_version"] == "1.0" and body["source_file"] == "invoice_001.pdf"
        assert body["status"] == "valid" and body["invoices"][0]["total"] == "864.00"

        # Reconnect after seq 2 replays the rest, ending with the terminal event.
        replay = read_sse(c, job_id, last_id=2)
        assert replay[0]["seq"] == 3 and replay[-1]["terminal"]

        assert c.delete(f"/api/jobs/{job_id}").status_code == 204
        assert c.get(f"/api/jobs/{job_id}/result").status_code == 404


def test_409_while_running_and_jobs_are_independent(simple_pdf, settings):
    gate = threading.Event()
    providers = iter([BlockingProvider(gate, extracts=[extracted()]), FakeProvider(extracts=[extracted(total="1.00")], decisions=[decision("stop", fields=[])])])
    with make_client(settings, lambda: next(providers)) as c:
        a = c.post("/api/process", files={"file": ("a.pdf", simple_pdf.read_bytes(), "application/pdf")}).json()["job_id"]
        time.sleep(0.2)
        b = c.post("/api/process", files={"file": ("b.pdf", simple_pdf.read_bytes(), "application/pdf")}).json()["job_id"]
        assert wait_terminal(c, b)["status"] == "needs_review"
        assert c.get(f"/api/jobs/{a}/result").status_code == 409
        assert c.delete(f"/api/jobs/{a}").status_code == 409
        gate.set()
        assert wait_terminal(c, a)["status"] == "completed"
        assert c.get(f"/api/jobs/{a}/result").json()["source_file"] == "a.pdf"


def test_rejects_bad_uploads(settings, tmp_path):
    settings.max_file_mb = 1
    with make_client(settings, lambda: FakeProvider(extracts=[extracted()])) as c:
        r = c.post("/api/process", files={"file": ("x.pdf", b"not a pdf", "application/pdf")})
        assert r.status_code == 422 and "not a PDF" in r.json()["detail"]
        r = c.post("/api/process", files={"file": ("big.pdf", b"%PDF-" + b"0" * (2 * 1024 * 1024), "application/pdf")})
        assert r.status_code == 413
        assert c.get("/api/jobs/nope").status_code == 404


def test_provider_failure_is_explicit_processing_error(simple_pdf, settings):
    class Broken(FakeProvider):
        def identify(self, images):
            from backend.tools.extraction import ProviderError
            raise ProviderError("Could not reach the vision provider.")

    with make_client(settings, lambda: Broken()) as c:
        job_id = c.post("/api/process", files={"file": ("a.pdf", simple_pdf.read_bytes(), "application/pdf")}).json()["job_id"]
        info = wait_terminal(c, job_id)
        assert info["status"] == "failed" and "vision provider" in info["error"]
        body = c.get(f"/api/jobs/{job_id}/result").json()
        assert body["status"] == "failed" and body["issues"][0]["code"] == "PROCESSING_ERROR"


def test_expiry_removes_terminal_jobs(simple_pdf, settings):
    settings.retention_minutes = 0
    with make_client(settings, lambda: FakeProvider(extracts=[extracted()])) as c:
        job_id = c.post("/api/process", files={"file": ("a.pdf", simple_pdf.read_bytes(), "application/pdf")}).json()["job_id"]
        wait_terminal(c, job_id)
        reg = c.app.state.registry
        workdir = reg.jobs[job_id].workdir
        assert reg.expire() == 1
        assert not workdir.exists()
        assert c.get(f"/api/jobs/{job_id}").status_code == 404
