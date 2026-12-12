"""Shared fixtures: a local synthetic model endpoint and the sample case."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = ROOT / "examples" / "essay-grading-case.json"


class ModelState:
    """Mutable state of the synthetic model endpoint."""

    def __init__(self) -> None:
        self.content: str = "{}"
        self.status: int = 200
        self.delay: float = 0.0
        self.requests: int = 0
        self.last_body: dict[str, Any] | None = None
        self.base_url: str = ""
        self.queue: list[str] = []

    def answer(self, payload: dict[str, Any] | str) -> None:
        if isinstance(payload, str):
            self.content = payload
        else:
            self.content = json.dumps(payload, ensure_ascii=False)

    def enqueue(self, payloads: list[dict[str, Any]] | dict[str, Any]) -> None:
        items = payloads if isinstance(payloads, list) else [payloads]
        self.queue = [json.dumps(item, ensure_ascii=False) for item in items]

    def fail(self, status: int) -> None:
        self.status = status
        self.content = "{}"


def _handler(state: ModelState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                state.last_body = json.loads(raw)
            except ValueError:
                state.last_body = None
            state.requests += 1
            if state.delay:
                time.sleep(state.delay)
            if state.queue:
                state.content = state.queue.pop(0)
            body = json.dumps(
                {"choices": [{"message": {"content": state.content}}]}, ensure_ascii=False
            ).encode("utf-8")
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            return None

    return Handler


@pytest.fixture
def model_server() -> ModelState:
    state = ModelState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def sample_case() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def model_env(monkeypatch: pytest.MonkeyPatch, model_server: ModelState) -> ModelState:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "5")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    return model_server
