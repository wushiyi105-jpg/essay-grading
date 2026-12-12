"""Typer command line for essay_grading."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from essay_grading import __version__
from essay_grading.domain import ai_settings, engine, model
from essay_grading.domain.engine import CaseValidationError, GateRejected, load_case
from essay_grading.domain.plan import PlanError
from essay_grading.domain.store import Store

app = typer.Typer(help="作文批改：规则打底+模型点评，非纯大模型")
console = Console()

DEFAULT_DB = "build/essay-grading.sqlite3"


def _db_path(value: str | None) -> Path:
    return Path(value or os.environ.get("ESSAY_GRADING_DB") or DEFAULT_DB)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@app.command()
def intake(
    input_path: Annotated[Path, typer.Option("--input", "-i", exists=True, dir_okay=False)],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
) -> None:
    """校验输入并写出硬事实草稿（不调用模型）。"""
    try:
        draft = engine.build_draft(load_case(input_path))
    except (CaseValidationError, json.JSONDecodeError, OSError, ValueError) as exc:
        console.print(f"[red]输入无效：{exc}[/red]")
        raise typer.Exit(2) from exc
    _write_json(out, draft)
    console.print(f"[green]已写出草稿：{out}[/green]")


@app.command()
def run(
    input_path: Annotated[Path, typer.Option("--input", "-i", exists=True, dir_okay=False)],
    db: Annotated[str | None, typer.Option("--db")] = None,
    out: Annotated[Path | None, typer.Option("--out", "-o", dir_okay=False)] = None,
) -> None:
    """调用运行时模型批改，过门禁后落库。"""
    ai_settings.apply_env()
    try:
        payload = engine.run_review(load_case(input_path))
    except (CaseValidationError, model.ModelError, GateRejected, OSError) as exc:
        console.print(f"[red]批改失败：{exc}[/red]")
        raise typer.Exit(3) from exc
    store = Store(_db_path(db))
    store.upsert(payload, payload["sheet_markdown"], _now())
    if out is not None:
        _write_json(out, payload)
    console.print(
        f"[green]{payload['review_id']}[/green] 总分 {payload['facts']['scores']['total']}"
        f"（{payload['facts']['scores']['band']}），门禁 {payload['gate']['checks_count']} 项通过"
    )


@app.command()
def agent(
    input_path: Annotated[Path, typer.Option("--input", "-i", exists=True, dir_okay=False)],
    db: Annotated[str | None, typer.Option("--db")] = None,
    out: Annotated[Path | None, typer.Option("--out", "-o", dir_okay=False)] = None,
) -> None:
    """模型先查证据，再输出批注稿并落库。"""
    ai_settings.apply_env()
    try:
        payload = engine.run_agent_review(load_case(input_path))
    except (CaseValidationError, model.ModelError, GateRejected, PlanError, OSError) as exc:
        console.print(f"[red]批改失败：{exc}[/red]")
        raise typer.Exit(3) from exc
    store = Store(_db_path(db))
    store.upsert(payload, payload["sheet_markdown"], _now())
    if out is not None:
        _write_json(out, payload)
    plan = payload.get("agent_plan") or {}
    console.print(
        f"[green]{payload['review_id']}[/green] 总分 {payload['facts']['scores']['total']}"
        f"（{payload['facts']['scores']['band']}），门禁 {payload['gate']['checks_count']} 项通过，"
        f"证据 {plan.get('tool_calls', 0)} 次 / {plan.get('step_count', 0)} 步"
    )


@app.command()
def show(
    review_id: Annotated[str, typer.Option("--review-id")],
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """查看某次批改的要点。"""
    record = Store(_db_path(db)).get(review_id)
    if record is None:
        console.print(f"[red]未找到 {review_id}[/red]")
        raise typer.Exit(1)
    payload = record["payload"]
    console.print(f"{payload['review_id']} status={payload['status']}")
    console.print(
        f"总分 {payload['facts']['scores']['total']}（{payload['facts']['scores']['band']}）"
        f" 问题 {payload['facts']['counts']['problems']}"
    )
    console.print(payload["output"]["summary"])


@app.command()
def export(
    review_id: Annotated[str, typer.Option("--review-id")],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """导出 markdown 成稿。"""
    record = Store(_db_path(db)).get(review_id)
    if record is None:
        console.print(f"[red]未找到 {review_id}[/red]")
        raise typer.Exit(1)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(record["sheet_markdown"], encoding="utf-8")
    console.print(f"[green]已导出：{out}[/green]")


@app.command()
def revise(
    review_id: Annotated[str, typer.Option("--review-id")],
    edits_path: Annotated[Path, typer.Option("--edits", exists=True, dir_okay=False)],
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """用人工编辑替换批注/修订后重跑门禁。"""
    store = Store(_db_path(db))
    record = store.get(review_id)
    if record is None:
        console.print(f"[red]未找到 {review_id}[/red]")
        raise typer.Exit(1)
    try:
        edits = json.loads(edits_path.read_text(encoding="utf-8"))
        payload = engine.apply_edits(record["payload"], edits)
    except (GateRejected, json.JSONDecodeError, OSError) as exc:
        console.print(f"[red]改写被拒：{exc}[/red]")
        raise typer.Exit(3) from exc
    store.upsert(payload, payload["sheet_markdown"], _now())
    console.print(
        f"[green]{payload['review_id']}[/green] 已生成新版本，门禁 "
        f"{payload['gate']['checks_count']} 项通过"
    )


@app.command()
def confirm(
    review_id: Annotated[str, typer.Option("--review-id")],
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """确认成稿（校验摘要后锁定）。"""
    store = Store(_db_path(db))
    record = store.get(review_id)
    if record is None:
        console.print(f"[red]未找到 {review_id}[/red]")
        raise typer.Exit(1)
    try:
        payload = engine.confirm_review(record["payload"], _now())
    except GateRejected as exc:
        console.print(f"[red]确认失败：{exc}[/red]")
        raise typer.Exit(3) from exc
    store.upsert(payload, payload["sheet_markdown"], _now())
    console.print(f"[green]{payload['review_id']}[/green] 已确认")


@app.command()
def history(db: Annotated[str | None, typer.Option("--db")] = None) -> None:
    """列出本库中的批改记录。"""
    store = Store(_db_path(db))
    for row in store.list_reviews():
        console.print(
            f"{row['review_id']} {row['case_id']} status={row['status']} "
            f"total={row['total']}（{row['band']}） updated={row['updated_at']}"
        )
    console.print(json.dumps(store.summary(), ensure_ascii=False))


@app.command("settings-show")
def settings_show() -> None:
    """查看当前生效的模型配置（密钥只显示末四位）。"""
    console.print(json.dumps(ai_settings.settings_view(), ensure_ascii=False, indent=2))


@app.command("settings-set")
def settings_set(
    base_url: Annotated[str, typer.Option("--base-url")],
    model_name: Annotated[str, typer.Option("--model")],
    api_key: Annotated[str | None, typer.Option("--api-key")] = None,
) -> None:
    """保存 BYOK 模型配置到本机 SQLite。"""
    try:
        view = ai_settings.save_settings(base_url, model_name, api_key)
    except ValueError as exc:
        console.print(f"[red]保存失败：{exc}[/red]")
        raise typer.Exit(2) from exc
    console.print(
        f"[green]已保存[/green] 来源 {view['source']}，密钥 {view['key_masked'] or '未配置'}"
    )


@app.command("settings-clear")
def settings_clear() -> None:
    """清除已保存的 API Key。"""
    view = ai_settings.clear_key()
    console.print(f"[green]已清除密钥[/green] 来源 {view['source']}")


@app.command("settings-probe")
def settings_probe() -> None:
    """用已保存配置做一次最小模型探测。"""
    try:
        result = ai_settings.probe_saved()
    except (model.ModelError, ValueError) as exc:
        console.print(f"[red]探测失败：{exc}[/red]")
        raise typer.Exit(3) from exc
    console.print(f"[green]探测成功[/green] {json.dumps(result, ensure_ascii=False)}")


@app.command()
def doctor() -> None:
    """报告包版本、样例与配置状态。"""
    sample = Path(__file__).resolve().parents[2] / "examples" / "essay-grading-case.json"
    view = ai_settings.settings_view()
    console.print(f"package=essay_grading version={__version__}")
    console.print(f"sample={'ok' if sample.exists() else 'missing'} path={sample}")
    console.print(
        f"model={'configured' if view['base_url'] and view['model'] else 'unset'} "
        f"source={view['source']}"
    )
    if not sample.exists():
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
