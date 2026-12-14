"""FastAPI entry point for essay-grading: API plus seven pages."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from essay_grading import __version__
from essay_grading.domain import ai_settings, engine, model, store
from essay_grading.domain.engine import CaseValidationError, GateRejected
from essay_grading.domain.model import ModelError
from essay_grading.domain.plan import PlanError

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PATH = ROOT / "examples" / "essay-grading-case.json"
TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
STATIC = Path(__file__).resolve().parents[1] / "static"

app = FastAPI(title="作文批改", version=__version__)
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES))


def _store() -> store.Store:
    return store.Store(store.db_path())


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _page(request: Request, name: str, title: str, **extra: Any) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name=name,
        context={"title": title, "version": __version__, **extra},
    )


@app.get("/", response_class=HTMLResponse)
def landing(request: Request) -> HTMLResponse:
    return _page(request, "landing.html", "作文批改 · 规则打底与模型批注")


@app.get("/workbench", response_class=HTMLResponse)
def workbench(request: Request) -> HTMLResponse:
    return _page(request, "workbench.html", "工作台 · 作文批改")


@app.get("/detail/{review_id}", response_class=HTMLResponse)
def detail_page(request: Request, review_id: str) -> HTMLResponse:
    return _page(request, "detail.html", "批注详情 · 作文批改", review_id=review_id)


@app.get("/method", response_class=HTMLResponse)
def method(request: Request) -> HTMLResponse:
    return _page(request, "method.html", "批改方法 · 作文批改")


@app.get("/assistant", response_class=HTMLResponse)
def assistant(request: Request) -> HTMLResponse:
    return _page(request, "assistant.html", "模型助手 · 作文批改")


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request) -> HTMLResponse:
    return _page(request, "settings.html", "模型设置 · 作文批改")


@app.get("/about", response_class=HTMLResponse)
def about(request: Request) -> HTMLResponse:
    return _page(request, "about.html", "可靠性 · 作文批改")


def _record(review_id: str) -> dict[str, Any]:
    record = _store().get(review_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"未找到 {review_id}")
    return record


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


@app.post("/agent/reviews")
def create_agent_review(case: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = engine.run_agent_review(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ModelError as exc:
        raise HTTPException(status_code=502, detail=f"模型失败：{exc}") from exc
    except GateRejected as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "模型输出未通过门禁",
                "failures": exc.report.get("failed", []),
            },
        ) from exc
    except PlanError as exc:
        raise HTTPException(status_code=409, detail=f"规划被拒绝：{exc}") from exc
    _store().upsert(payload, payload["sheet_markdown"], _now())
    return payload


@app.get("/reviews")
def list_reviews() -> dict[str, Any]:
    database = _store()
    return {"reviews": database.list_reviews(), "summary": database.summary()}


@app.get("/reviews/{review_id}")
def get_review(review_id: str) -> dict[str, Any]:
    payload = _record(review_id)["payload"]
    return {
        "review_id": payload["review_id"],
        "status": payload["status"],
        "case_id": payload["case_id"],
        "title": payload["title"],
        "facts": payload["facts"],
        "output": payload["output"],
        "original_output": payload.get("original_output"),
        "model_output": payload.get("model_output"),
        "edited": payload.get("edited", False),
        "original_output_sha256": payload.get("original_output_sha256", ""),
        "model_output_sha256": payload.get("model_output_sha256", ""),
        "edited_output_sha256": payload.get("edited_output_sha256", ""),
        "edit_log": payload.get("edit_log", []),
        "edits": payload.get("edits", []),
        "scores": payload["facts"]["scores"],
        "counts": payload["facts"]["counts"],
        "structure": payload["facts"]["structure"],
        "problems": payload["facts"]["problems"],
        "gate": payload["gate"],
        "agent_plan": payload.get("agent_plan"),
        "input_sha256": payload["input_sha256"],
        "facts_sha256": payload["facts_sha256"],
        "plan_sha256": payload.get("plan_sha256", ""),
        "final_sha256": payload["final_sha256"],
        "sheet_sha256": payload["sheet_sha256"],
    }


@app.get("/reviews/{review_id}/card")
def get_card(review_id: str) -> dict[str, Any]:
    payload = _record(review_id)["payload"]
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
    return _record(review_id)["sheet_markdown"]


@app.post("/reviews/{review_id}/edits")
def edit_review(review_id: str, edits: dict[str, Any]) -> dict[str, Any]:
    record = _record(review_id)
    try:
        payload = engine.apply_edits(record["payload"], edits)
    except GateRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _store().upsert(payload, payload["sheet_markdown"], _now())
    return {
        "review_id": payload["review_id"],
        "status": payload["status"],
        "gate_checks": payload["gate"]["checks_count"],
    }


@app.post("/reviews/{review_id}/confirm")
def confirm_review(review_id: str) -> dict[str, Any]:
    record = _record(review_id)
    try:
        payload = engine.confirm_review(record["payload"], _now())
    except GateRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _store().upsert(payload, payload["sheet_markdown"], _now())
    return {"review_id": payload["review_id"], "status": payload["status"]}


@app.get("/sample")
def sample() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    return ai_settings.settings_view()


@app.post("/api/settings")
def save_settings(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return ai_settings.save_settings(
            str(payload.get("base_url", "")),
            str(payload.get("model", "")),
            payload.get("api_key"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/settings/probe")
def probe_settings() -> dict[str, Any]:
    try:
        return ai_settings.probe_saved()
    except (ModelError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/settings/clear-key")
def clear_key() -> dict[str, Any]:
    return ai_settings.clear_key()


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}
