"""A slow upload (OCR on a slow CPU) must not freeze the server.

On Render's free CPU, OCR takes 10-25 s. If that work runs on the event loop,
/health stops answering, Render restarts the app mid-request and the user gets
a 502. Here a 2-second fake extraction stands in for OCR.
"""
import threading
import time

from conftest import sample_bytes


def test_health_answers_while_an_upload_is_being_read(app, anon, monkeypatch):
    from fastapi.testclient import TestClient
    import app.services as services
    from conftest import PASSWORD
    real_extract = services.extract

    def slow_extract(data, ocr_enabled=True):
        time.sleep(2.0)  # blocking work, like Tesseract
        return real_extract(data, ocr_enabled=False)

    monkeypatch.setattr(services, "extract", slow_extract)
    done = {}
    # One client inside `with` = one shared event loop for all its requests, like one uvicorn process.
    with TestClient(app) as c:
        assert c.post("/api/login", json={"username": "lead1", "password": PASSWORD}).status_code == 200
        _run(c, done)
    assert done["health_status"] == 200
    assert done["upload_status"] == 201
    assert done["health_seconds"] < 1.0, f"/health was blocked for {done['health_seconds']:.1f}s by the upload"


def _run(c, done):

    def upload():
        r = c.post("/api/pos", files={"file": ("garbled.pdf", sample_bytes("sample_4_garbled.pdf"), "application/pdf")})
        done["upload_status"] = r.status_code

    t = threading.Thread(target=upload)
    t.start()
    time.sleep(0.5)  # upload is now inside the slow extraction
    started = time.perf_counter()
    done["health_status"] = c.get("/health").status_code
    done["health_seconds"] = time.perf_counter() - started
    t.join()
