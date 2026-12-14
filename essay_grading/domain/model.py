"""Runtime model client for essay-grading.

The model reads the program-computed essay facts and writes layered annotations,
local revisions and highlights. Missing configuration, timeouts, non-2xx
responses and malformed output fail loudly; no sheet is built from a fake answer.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

SYSTEM_PROMPT = """你是语文教研组的作文批改助手。程序已经算出这篇作文的硬指标：
字数、段数与段落字数、各文体必备要素的命中情况、长句与逗号连句、口头词重复与空泛词密度、
错别字（对照表命中）与中英标点混用，并按评分细则给出内容/结构/语言/规范四维得分、总分与等级。
这些数字不是你的判断，是既成事实。

你只做程序做不到的四件事：
1. 写一段综述，说明这篇作文的整体水平、主要问题面与本次批改口径；
2. 对每个程序标出的问题写一条分层批注（字词 / 句子 / 段落 / 篇章），说清问题与怎么改；
3. 给出可采纳的局部修订：原文片段 → 改后片段，只改这一段这一句，不许整篇代写；
4. 指出 3-5 处真实优点，引用原文。

硬性规则：
- summary 必须 80-500 字；引用分数时必须与程序总分完全一致，引用字数、段数也必须一致；
- annotations 必须覆盖程序标出的每一个问题锚点（anchor 与 problem_refs 都要能对上），
  不得新增程序没有的问题；level 只能是 字词 / 句子 / 段落 / 篇章；
- quote 必须逐字摘自该锚点所在段落，不得改写、不得拼接两处；
- suggestion 15-160 字，必须给出可执行动作（改为、删去、补上、调整、拆分、合并、替换、缩短）；
- revisions 只做局部修订：original 必须逐字来自原文，revised 与 original 不同且不超过 200 字，
  且必须覆盖全部「阻断」级问题；
- highlights 3-5 条，quote 逐字来自原文，point 15-120 字；
- 禁止出现：无需修改、不必修改、没有问题、完美无缺、直接满分、忽略、删除整段、我来代写、改成满分；
- 不得声称「没有错别字」「无病句」，也不得把错别字说成正确写法；
- 不得给出与程序不同的总分、字数、段数结论。

只输出一个 JSON 对象，不要 Markdown 代码块，键固定为：
{
  "summary": "80-500 字综述",
  "annotations": [
    {"anchor": "P02:F-TYPO", "level": "字词", "quote": "按耐不住地来回走动",
     "issue": "「按耐」是错别字，应为「按捺」",
     "suggestion": "把「按耐」改为「按捺」，再读一遍确认",
     "problem_refs": ["P02:F-TYPO"]}
  ],
  "revisions": [
    {"anchor": "P02:F-TYPO", "original": "按耐不住地来回走动",
     "revised": "按捺不住地来回走动", "reason": "改正错别字，句子其余部分不动",
     "problem_refs": ["P02:F-TYPO"]}
  ],
  "highlights": [
    {"anchor": "P04", "quote": "长跑比的不是速度，而是谁能坚持到最后",
     "point": "用人物语言点题，比直接抒情更有力"}
  ]
}
annotations 与 revisions 都要恰好覆盖对应问题，不得遗漏阻断项。"""


class ModelError(RuntimeError):
    """Base class for explicit model failures."""


class ModelNotConfigured(ModelError):
    """Raised when base url / model name are absent."""


class ModelTimeout(ModelError):
    """Raised when the model call exceeds the configured timeout."""


class ModelHTTPError(ModelError):
    """Raised on non-2xx model responses."""


class ModelOutputError(ModelError):
    """Raised when the model answer is not the required JSON object."""


@dataclass(frozen=True)
class ModelConfig:
    base_url: str
    model: str
    api_key: str
    timeout: float


class Transport(Protocol):
    def post(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        """Return the decoded JSON response body."""


def config_from_env(env: dict[str, str] | None = None) -> ModelConfig:
    source = os.environ if env is None else env
    base_url = (source.get("LLM_BASE_URL") or "").strip().rstrip("/")
    model = (source.get("LLM_MODEL") or "").strip()
    if not base_url or not model:
        raise ModelNotConfigured("LLM_BASE_URL 与 LLM_MODEL 必须配置；未配置时不会生成正式结果")
    timeout = float(source.get("LLM_TIMEOUT_SECONDS") or 30)
    return ModelConfig(
        base_url=base_url,
        model=model,
        api_key=source.get("LLM_API_KEY", ""),
        timeout=timeout,
    )


def resolve_config() -> ModelConfig:
    """Resolve the live environment/SQLite configuration at call time."""
    from essay_grading.domain import ai_settings

    return ai_settings.effective_config()


class HttpTransport:
    """httpx transport; one attempt, no silent retries."""

    def __init__(self, timeout: float) -> None:
        self._timeout = timeout

    def post(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise ModelTimeout(f"模型调用超时（{self._timeout}s）") from exc
        except httpx.HTTPError as exc:
            raise ModelHTTPError(f"模型调用失败：{exc}") from exc
        if response.status_code >= 400:
            raise ModelHTTPError(f"模型返回 HTTP {response.status_code}: {response.text[:200]}")
        try:
            return response.json()
        except ValueError as exc:
            raise ModelOutputError("模型响应不是 JSON") from exc


def model_facts(facts: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": facts["title"],
        "grade": facts["grade"],
        "genre": facts["genre"],
        "prompt": facts["prompt"],
        "paragraphs": [
            {"pid": row["pid"], "chars": row["chars"], "text": row["text"]}
            for row in facts["paragraphs"]
        ],
        "problems": [
            {
                "anchor": item["anchor"],
                "code": item["code"],
                "name": item["name"],
                "severity": item["severity"],
                "paragraph": item["paragraph"],
                "evidence": item["evidence"],
                "detail": item["detail"],
                "required_verdict": item["required_verdict"],
            }
            for item in facts["problems"]
        ],
        "counts": facts["counts"],
        "structure": facts["structure"],
        "scores": facts["scores"],
        "elements": facts["elements"],
    }


def build_payload(case: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    user_payload = {
        "case_id": case["case_id"],
        "context": case["context"],
        "user_preferences": case.get("user_preferences", []),
        "facts": model_facts(facts),
    }
    return {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": "以下为唯一事实来源，请按系统提示输出 JSON：\n"
                + json.dumps(user_payload, ensure_ascii=False, sort_keys=True),
            },
        ]
    }


def _extract_content(response: dict[str, Any]) -> str:
    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelOutputError("模型响应缺少 choices[0].message.content") from exc
    if not isinstance(content, str) or not content.strip():
        raise ModelOutputError("模型返回了空内容")
    return content.strip()


def _strip_fence(text: str) -> str:
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return text


def parse_output(text: str) -> dict[str, Any]:
    body = _strip_fence(text)
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ModelOutputError(f"模型输出不是合法 JSON：{exc.msg}") from exc
    if not isinstance(data, dict):
        raise ModelOutputError("模型输出必须是 JSON 对象")
    expected = {"summary", "annotations", "revisions", "highlights"}
    missing = expected - set(data)
    extra = set(data) - expected
    if missing:
        raise ModelOutputError(f"模型输出缺少键：{sorted(missing)}")
    if extra:
        raise ModelOutputError(f"模型输出包含未知键：{sorted(extra)}")
    if not isinstance(data["summary"], str):
        raise ModelOutputError("summary 必须是字符串")
    for key in ("annotations", "revisions", "highlights"):
        if not isinstance(data[key], list):
            raise ModelOutputError(f"{key} 必须是数组")
    return data


def call_model(
    case: dict[str, Any],
    facts: dict[str, Any],
    config: ModelConfig | None = None,
    transport: Transport | None = None,
) -> tuple[dict[str, Any], int]:
    """Return (parsed_output, http_requests)."""
    cfg = config if config is not None else resolve_config()
    client = transport or HttpTransport(cfg.timeout)
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    body = client.post(
        f"{cfg.base_url}/chat/completions",
        headers,
        {
            "model": cfg.model,
            "temperature": 0,
            "messages": build_payload(case, facts)["messages"],
        },
    )
    return parse_output(_extract_content(body)), 1


PLANNER_SYSTEM = """你是语文教研组的作文批改规划器。
必须遵循 tool-or-final 协议，每次只输出一个 JSON 对象。
允许两种动作，键集必须精确匹配：
1. 查证据：{"action":"tool","tool":"工具名","args":{...},"reason":"为什么现在查它"}
2. 收口：{"action":"final","output":{四个正式键},"reason":"为什么证据已足够"}

规则：
- 最多 5 步；final 之前必须至少成功调用一个只读工具，不能凭记忆直接收口。
- 工具只读，返回字数、段落、句子、问题锚点、四维得分与来源；不得要求修改这些事实。
- final 的 output 必须与直接批改任务同一 schema，且只能基于工具实际返回的证据。
- 不得整篇代写，不得建议删除整段或忽略阻断问题。
- 只输出 JSON，不要 Markdown 代码块，不要解释文本。

final output 固定四键：
{
  "summary": "80-500 字综述：整体水平、主要问题面与批改口径",
  "annotations": [
    {"anchor": "P02:F-TYPO", "level": "字词", "quote": "原文片段",
     "issue": "问题说明", "suggestion": "可执行改法", "problem_refs": ["P02:F-TYPO"]}
  ],
  "revisions": [
    {"anchor": "P02:F-TYPO", "original": "原文片段", "revised": "改后片段",
     "reason": "改动理由", "problem_refs": ["P02:F-TYPO"]}
  ],
  "highlights": [
    {"anchor": "P04", "quote": "原文片段", "point": "优点说明"}
  ]
}
annotations 与 revisions 都要恰好覆盖对应问题，不得遗漏阻断项。"""


def _json_object(text: str) -> dict[str, Any]:
    body = _strip_fence(text)
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ModelOutputError(f"模型输出不是合法 JSON：{exc.msg}") from exc
    if not isinstance(data, dict):
        raise ModelOutputError("模型输出必须是 JSON 对象")
    return data


def chat_json(
    messages: list[dict[str, str]],
    config: ModelConfig | None = None,
    transport: Transport | None = None,
) -> dict[str, Any]:
    """One model decision; no hidden retries."""
    cfg = config if config is not None else resolve_config()
    client = transport or HttpTransport(cfg.timeout)
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    body = client.post(
        f"{cfg.base_url}/chat/completions",
        headers,
        {"model": cfg.model, "temperature": 0, "messages": messages},
    )
    return _json_object(_extract_content(body))


def planner_messages(
    case: dict[str, Any],
    facts: dict[str, Any],
    state: dict[str, Any],
    trace: list[dict[str, Any]],
) -> list[dict[str, str]]:
    history = [
        {
            "step": item.get("step"),
            "action": item.get("action"),
            "tool": item.get("tool"),
            "args": item.get("args"),
            "reason": item.get("reason"),
            "ok": item.get("ok"),
            "observation": item.get("observation"),
            "observation_sha256": item.get("observation_sha256"),
            "error": item.get("error"),
        }
        for item in trace
        if item.get("action") == "tool"
    ]
    payload = {
        "case_id": case["case_id"],
        "context": case["context"],
        "step": state["step"],
        "tools": state["tools"],
        "facts": model_facts(facts),
        "previous_steps": history,
    }
    return [
        {"role": "system", "content": PLANNER_SYSTEM},
        {
            "role": "user",
            "content": (
                "以下为唯一证据。请决定下一步：查一个工具，或证据足够时输出 final。\n"
                + json.dumps(payload, ensure_ascii=False, sort_keys=True)
            ),
        },
    ]


def probe_model(
    config: ModelConfig | None = None,
    transport: Transport | None = None,
) -> dict[str, Any]:
    cfg = config if config is not None else resolve_config()
    data = chat_json(
        [{"role": "user", "content": "只输出一个 JSON 对象：{\"ok\": true}"}],
        config=cfg,
        transport=transport,
    )
    if data.get("ok") is not True:
        raise ModelOutputError("探测响应缺少 ok=true")
    return {"status": "ok", "model": cfg.model, "base_url": cfg.base_url}

