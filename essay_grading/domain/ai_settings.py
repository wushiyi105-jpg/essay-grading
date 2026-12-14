"""BYOK runtime model settings for essay-grading (single-row SQLite)."""

from __future__ import annotations

import base64
import hashlib
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from essay_grading.domain.model import (
    ModelConfig,
    ModelError,
    ModelNotConfigured,
    probe_model,
)
from essay_grading.domain.store import db_path

ENV_FIELDS = ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "LLM_TIMEOUT_SECONDS")


def _secret() -> bytes:
    salt = os.getenv("ESSAY_GRADING_SETTINGS_SECRET", "essay-grading-local-settings")
    return hashlib.sha256(salt.encode("utf-8")).digest()


def _xor(data: bytes) -> bytes:
    key = _secret()
    return bytes(byte ^ key[index % len(key)] for index, byte in enumerate(data))


def seal(value: str) -> str:
    nonce = uuid.uuid4().bytes
    return "v1:" + base64.urlsafe_b64encode(nonce + _xor(value.encode("utf-8"))).decode("ascii")


def unseal(token: str) -> str:
    if not token.startswith("v1:"):
        raise ValueError("unsupported sealed key format")
    raw = base64.urlsafe_b64decode(token[3:].encode("ascii"))
    if len(raw) < 17:
        raise ValueError("sealed key is truncated")
    return _xor(raw[16:]).decode("utf-8")


def mask_key(value: str) -> str:
    if not value:
        return ""
    return "••••" + (value[-4:] if len(value) >= 4 else value)


class SettingsStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or db_path()
        if self.path.parent != Path("."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    base_url TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    key_sealed TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute("INSERT OR IGNORE INTO ai_settings (id, updated_at) VALUES (1, '')")
            conn.commit()

    def _row(self) -> tuple[str, str, str, str]:
        with sqlite3.connect(self.path) as conn:
            row = conn.execute(
                "SELECT base_url, model, key_sealed, updated_at FROM ai_settings WHERE id = 1"
            ).fetchone()
        return row or ("", "", "", "")

    def save(self, base_url: str, model: str, api_key: str | None) -> dict[str, Any]:
        sealed = self._row()[2]
        if api_key is not None and api_key.strip():
            sealed = seal(api_key.strip())
        stamp = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                "UPDATE ai_settings SET base_url = ?, model = ?, key_sealed = ?, updated_at = ? "
                "WHERE id = 1",
                (base_url.strip(), model.strip(), sealed, stamp),
            )
            conn.commit()
        return self.view()

    def clear_key(self) -> dict[str, Any]:
        stamp = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                "UPDATE ai_settings SET key_sealed = '', updated_at = ? WHERE id = 1",
                (stamp,),
            )
            conn.commit()
        return self.view()

    def _saved(self) -> dict[str, str]:
        base_url, model, sealed, _updated = self._row()
        try:
            key = unseal(sealed) if sealed else ""
        except ValueError:
            key = ""
        return {
            "LLM_BASE_URL": base_url.strip(),
            "LLM_MODEL": model.strip(),
            "LLM_API_KEY": key,
        }

    def _environment(self) -> dict[str, str]:
        return {name: os.getenv(name, "").strip() for name in ENV_FIELDS}

    def resolved(self) -> dict[str, Any]:
        """Resolve every field independently; non-empty environment wins over SQLite."""
        saved = self._saved()
        environment = self._environment()
        values: dict[str, str] = {}
        sources: dict[str, str] = {}
        for name in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"):
            if environment[name]:
                values[name] = environment[name]
                sources[name] = "environment"
            elif saved[name]:
                values[name] = saved[name]
                sources[name] = "database"
            else:
                values[name] = ""
                sources[name] = "unset"
        values["LLM_TIMEOUT_SECONDS"] = environment["LLM_TIMEOUT_SECONDS"] or "30"
        sources["LLM_TIMEOUT_SECONDS"] = (
            "environment" if environment["LLM_TIMEOUT_SECONDS"] else "unset"
        )
        active = {source for source in sources.values() if source != "unset"}
        if not active:
            overall = "unset"
        elif active == {"environment"}:
            overall = "environment"
        elif active == {"database"}:
            overall = "database"
        else:
            overall = "mixed"
        return {
            "values": values,
            "sources": sources,
            "source": overall,
            "saved": saved,
            "updated_at": self._row()[3],
        }

    def view(self) -> dict[str, Any]:
        resolved = self.resolved()
        values = resolved["values"]
        saved = resolved["saved"]
        return {
            "base_url": values["LLM_BASE_URL"],
            "model": values["LLM_MODEL"],
            "key_masked": mask_key(values["LLM_API_KEY"]),
            "has_key": bool(values["LLM_API_KEY"]),
            "updated_at": resolved["updated_at"],
            "source": resolved["source"],
            "sources": resolved["sources"],
            "saved": {
                "base_url": saved["LLM_BASE_URL"],
                "model": saved["LLM_MODEL"],
                "key_masked": mask_key(saved["LLM_API_KEY"]),
                "has_key": bool(saved["LLM_API_KEY"]),
            },
            "timeout_seconds": values["LLM_TIMEOUT_SECONDS"],
        }


def save_settings(base_url: str, model: str, api_key: str | None = None) -> dict[str, Any]:
    if not base_url.strip() or not model.strip():
        raise ValueError("base_url 与 model 均不能为空")
    return SettingsStore().save(base_url, model, api_key)


def clear_key() -> dict[str, Any]:
    return SettingsStore().clear_key()


def settings_view() -> dict[str, Any]:
    return SettingsStore().view()


def effective_config() -> ModelConfig:
    """Resolve the live configuration at call time; never mutate os.environ."""
    resolved = SettingsStore().resolved()
    values = resolved["values"]
    base_url = values["LLM_BASE_URL"]
    model = values["LLM_MODEL"]
    if not base_url or not model:
        raise ModelNotConfigured("LLM_BASE_URL 与 LLM_MODEL 必须配置；未配置时不会生成正式结果")
    return ModelConfig(
        base_url=base_url.rstrip("/"),
        model=model,
        api_key=values["LLM_API_KEY"],
        timeout=float(values["LLM_TIMEOUT_SECONDS"]),
    )


def probe_saved() -> dict[str, Any]:
    cfg = effective_config()
    result = probe_model(config=cfg)
    if result.get("status") == "failed":
        raise ModelError(str(result.get("detail", "probe failed")))
    return result


def apply_env() -> None:
    """Compatibility no-op: callers resolve the live config on every request."""
    return None