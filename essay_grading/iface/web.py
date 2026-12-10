"""FastAPI entry point for essay_grading."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

from essay_grading import __version__
from essay_grading.domain import engine, model
from essay_grading.domain.engine import CaseValidationError, GateRejected
from essay_grading.domain.store import Store

app = FastAPI(title="作文批改", version=__version__)
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))
SAMPLE_PATH = Path(__file__).resolve().parents[2] / "examples" / "essay-grading-case.json"
DEFAULT_DB = "build/essay-grading.sqlite3"


def _store() -> Store:
    return Store(Path(os.environ.get("ESSAY_GRADING_DB") or DEFAULT_DB))


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    store = _store()
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "title": "作文批改",
            "difference": "规则打底+模型点评，非纯大模型",
            "model_task": "对原文给出分层批注和可采纳修订建议",
            "artifact": "作文批注与修订稿",
            "version": __version__,
            "reviews": store.list_reviews(),
            "summary": store.summary(),
        },
    )


@app.post("/intake")
def intake(case: dict[str, Any]) -> dict[str, Any]:
    try:
        return engine.build_draft(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/reviews")
def create_review(case: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = engine.run_review(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except model.ModelError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except GateRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _store().upsert(payload, payload["sheet_markdown"], _now())
    return {
        "review_id": payload["review_id"],
        "status": payload["status"],
        "total": payload["facts"]["scores"]["total"],
        "band": payload["facts"]["scores"]["band"],
        "gate_checks": payload["gate"]["checks_count"],
    }


@app.get("/reviews")
def list_reviews() -> dict[str, Any]:
    store = _store()
    return {"reviews": store.list_reviews(), "summary": store.summary()}


@app.get("/reviews/{review_id}")
def get_review(review_id: str) -> dict[str, Any]:
    record = _store().get(review_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"未找到 {review_id}")
    payload = record["payload"]
    return {
        "review_id": payload["review_id"],
        "status": payload["status"],
        "case_id": payload["case_id"],
        "title": payload["title"],
        "scores": payload["facts"]["scores"],
        "counts": payload["facts"]["counts"],
        "structure": payload["facts"]["structure"],
        "problems": payload["facts"]["problems"],
        "output": payload["output"],
        "gate": payload["gate"],
        "sheet_sha256": payload["sheet_sha256"],
    }


@app.get("/reviews/{review_id}/card")
def get_card(review_id: str) -> dict[str, Any]:
    record = _store().get(review_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"未找到 {review_id}")
    payload = record["payload"]
    return {
        "review_id": payload["review_id"],
        "status": payload["status"],
        "title": payload["title"],
        "total": payload["facts"]["scores"]["total"],
        "band": payload["facts"]["scores"]["band"],
        "dimensions": payload["facts"]["scores"]["dimensions"],
        "words": payload["facts"]["counts"]["words"],
        "paragraphs": payload["facts"]["counts"]["paragraphs"],
        "problems": payload["facts"]["counts"]["problems"],
        "blocking": payload["facts"]["counts"]["blocking"],
        "annotations": len(payload["output"]["annotations"]),
        "highlights": len(payload["output"]["highlights"]),
    }


@app.get("/reviews/{review_id}/sheet", response_class=PlainTextResponse)
def get_sheet(review_id: str) -> str:
    record = _store().get(review_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"未找到 {review_id}")
    return record["sheet_markdown"]


@app.post("/reviews/{review_id}/edits")
def edit_review(review_id: str, edits: dict[str, Any]) -> dict[str, Any]:
    store = _store()
    record = store.get(review_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"未找到 {review_id}")
    try:
        payload = engine.apply_edits(record["payload"], edits)
    except GateRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    store.upsert(payload, payload["sheet_markdown"], _now())
    return {"review_id": payload["review_id"], "status": payload["status"],
            "gate_checks": payload["gate"]["checks_count"]}


@app.post("/reviews/{review_id}/confirm")
def confirm_review(review_id: str) -> dict[str, Any]:
    store = _store()
    record = store.get(review_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"未找到 {review_id}")
    try:
        payload = engine.confirm_review(record["payload"], _now())
    except GateRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    store.upsert(payload, payload["sheet_markdown"], _now())
    return {"review_id": payload["review_id"], "status": payload["status"]}


@app.get("/sample")
def sample() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}
