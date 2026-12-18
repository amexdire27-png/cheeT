"""Load and validate PageMind configuration."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from utils import app_dir, expand_path, resource_dir

_log = logging.getLogger("pagemind.config")

DEFAULT_PROMPT = (
    "You are PageMind. Answer the actual question on the user's screen in "
    "1–3 short, precise sentences. No preamble."
)


@dataclass(frozen=True)
class Hotkeys:
    screenshot: str
    ocr: str
    dismiss: str
    abort: str
    start: str
    restart: str
    halt: str

    def display(self) -> dict[str, str]:
        return {
            "screenshot": format_hotkey(self.screenshot),
            "ocr": format_hotkey(self.ocr),
            "dismiss": format_hotkey(self.dismiss),
            "abort": format_hotkey(self.abort),
            "start": format_hotkey(self.start),
            "restart": format_hotkey(self.restart),
            "halt": format_hotkey(self.halt),
        }


@dataclass(frozen=True)
class Config:
    api_keys: tuple[str, ...]
    model: str
    fallback_models: tuple[str, ...]
    api_base: str
    request_timeout_seconds: int
    hotkeys: Hotkeys
    system_prompt: str
    notification_duration_seconds: int
    clipboard_threshold: int
    screenshot_folder: Path
    log_folder: Path
    source_path: Path

    @property
    def api_key(self) -> str:
        return self.api_keys[0] if self.api_keys else ""

    @property
    def backup_api_key(self) -> str:
        return self.api_keys[1] if len(self.api_keys) > 1 else ""


def _as_int(value: Any, default: int, *, minimum: int = 1, maximum: int = 120) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


HOTKEY_DEFAULTS = {
    "screenshot": "Ctrl+Alt+P",
    "ocr": "Ctrl+Alt+T",
    "dismiss": "Ctrl+Alt+X",
    "abort": "Ctrl+Alt+Z",
    "start": "Ctrl+Alt+Shift+G",
    "restart": "Ctrl+Alt+R",
    "halt": "Ctrl+Alt+Shift+Q",
}

_MOD_NAMES = {
    "ctrl": "<ctrl>",
    "control": "<ctrl>",
    "alt": "<alt>",
    "option": "<alt>",
    "shift": "<shift>",
    "win": "<cmd>",
    "windows": "<cmd>",
    "cmd": "<cmd>",
    "super": "<cmd>",
}
_MOD_LABELS = {
    "ctrl": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "cmd": "Win",
}


def _normalize_hotkey(raw: str, fallback: str) -> str:
    """Accept 'Ctrl+Alt+P', 'ctrl+alt+p', or '<ctrl>+<alt>+p'."""
    text = re.sub(r"\s+", "", (raw or "").strip())
    if not text:
        return fallback
    text = text.replace("-", "+")
    parts: list[str] = []
    for chunk in text.split("+"):
        token = chunk.strip().lower().strip("<>")
        if not token:
            continue
        if token in _MOD_NAMES:
            parts.append(_MOD_NAMES[token])
        elif len(token) == 1:
            parts.append(token)
        else:
            parts.append(f"<{token}>")
    if not parts:
        return fallback
    return "+".join(parts)


def format_hotkey(spec: str) -> str:
    """Turn an internal combo into a readable Ctrl+Alt+P label."""
    labels: list[str] = []
    for chunk in (spec or "").split("+"):
        token = chunk.strip().lower().strip("<>")
        if not token:
            continue
        if token in _MOD_LABELS:
            labels.append(_MOD_LABELS[token])
        elif len(token) == 1:
            labels.append(token.upper())
        else:
            labels.append(token[:1].upper() + token[1:])
    return "+".join(labels) if labels else spec


def _merge_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_dicts(merged[key], value)
        else:
            merged[key] = value
    return merged


def config_path() -> Path:
    return app_dir() / "config.json"


def example_path() -> Path:
    bundled = resource_dir() / "config.example.json"
    if bundled.exists():
        return bundled
    return app_dir() / "config.example.json"


def _clean_key(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text or text.upper().startswith("YOUR_"):
        return ""
    return text


def _collect_api_keys(merged: dict[str, Any]) -> tuple[str, ...]:
    found: list[str] = []

    def _add(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                _add(item)
            return
        key = _clean_key(value)
        if key and key not in found:
            found.append(key)

    _add(merged.get("api_keys"))
    _add(merged.get("api_key"))
    _add(merged.get("backup_api_key"))
    env_keys = os.environ.get("PAGEMIND_API_KEYS", "")
    if env_keys:
        _add([part.strip() for part in env_keys.split(",")])
    _add(os.environ.get("PAGEMIND_API_KEY", ""))
    _add(os.environ.get("PAGEMIND_BACKUP_API_KEY", ""))
    return tuple(found)


def ensure_config_file() -> Path:
    """Create config.json from the example on first run."""
    path = config_path()
    if path.exists():
        return path
    src = example_path()
    if src.exists():
        shutil.copyfile(src, path)
    else:
        path.write_text("{}", encoding="utf-8")
    return path


def load_config() -> Config:
    path = ensure_config_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"config.json is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("config.json must contain a JSON object")

    example: dict[str, Any] = {}
    if example_path().exists():
        try:
            parsed = json.loads(example_path().read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                example = parsed
        except json.JSONDecodeError:
            _log.warning("config.example.json is invalid; using built-in defaults")

    merged = _merge_dicts(example, data)
    hot = merged.get("hotkeys") or {}
    if not isinstance(hot, dict):
        hot = {}
    hot = {**HOTKEY_DEFAULTS, **{str(k): v for k, v in hot.items()}}
    api_keys = _collect_api_keys(merged)

    def _combo(name: str) -> str:
        default = _normalize_hotkey(HOTKEY_DEFAULTS[name], "")
        return _normalize_hotkey(str(hot.get(name) or ""), default)

    screenshot = _combo("screenshot")
    ocr = _combo("ocr")
    dismiss = _combo("dismiss")
    abort = _combo("abort")
    start = _combo("start")
    restart = _combo("restart")
    halt = _combo("halt")

    fallbacks_raw = merged.get("fallback_models")
    fallbacks: list[str] = []
    if isinstance(fallbacks_raw, list):
        for item in fallbacks_raw:
            name = str(item).strip()
            if name and name not in fallbacks:
                fallbacks.append(name)
    if not fallbacks:
        fallbacks = [
            "gemini-flash-lite-latest",
            "gemini-3.6-flash",
            "gemini-3.5-flash",
            "gemini-flash-latest",
        ]

    cfg = Config(
        api_keys=api_keys,
        model=str(merged.get("model") or "gemini-flash-lite-latest").strip(),
        fallback_models=tuple(fallbacks),
        api_base=str(
            merged.get("api_base")
            or "https://generativelanguage.googleapis.com/v1beta"
        ).rstrip("/"),
        request_timeout_seconds=_as_int(
            merged.get("request_timeout_seconds"), 25, minimum=8, maximum=60
        ),
        hotkeys=Hotkeys(
            screenshot=screenshot,
            ocr=ocr,
            dismiss=dismiss,
            abort=abort,
            start=start,
            restart=restart,
            halt=halt,
        ),
        system_prompt=str(merged.get("system_prompt") or DEFAULT_PROMPT).strip(),
        notification_duration_seconds=_as_int(
            merged.get("notification_duration_seconds"), 1, minimum=1, maximum=30
        ),
        clipboard_threshold=_as_int(
            merged.get("clipboard_threshold"), 180, minimum=40, maximum=5000
        ),
        screenshot_folder=expand_path(
            str(
                merged.get("screenshot_folder")
                or r"%LOCALAPPDATA%\.cache\syshelper\img"
            )
        ),
        log_folder=expand_path(
            str(merged.get("log_folder") or r"%LOCALAPPDATA%\.cache\syshelper\logs")
        ),
        source_path=path,
    )
    return cfg


def save_user_settings(
    *,
    api_keys: list[str],
    hotkeys: dict[str, str],
    model: str | None = None,
    notification_duration_seconds: int | None = None,
) -> Path:
    """Write keys, hotkeys, and optional extras into config.json. Keeps other fields."""
    path = ensure_config_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}

    cleaned: list[str] = []
    for raw in api_keys:
        key = _clean_key(raw)
        if key and key not in cleaned:
            cleaned.append(key)
    data["api_keys"] = cleaned
    data.pop("api_key", None)
    data.pop("backup_api_key", None)

    existing_hot = data.get("hotkeys") if isinstance(data.get("hotkeys"), dict) else {}
    merged_hot = dict(existing_hot)
    for name in HOTKEY_DEFAULTS:
        raw = str(hotkeys.get(name) or existing_hot.get(name) or HOTKEY_DEFAULTS[name])
        merged_hot[name] = format_hotkey(_normalize_hotkey(raw, HOTKEY_DEFAULTS[name]))
    data["hotkeys"] = merged_hot

    if model:
        data["model"] = str(model).strip()
    if notification_duration_seconds is not None:
        data["notification_duration_seconds"] = _as_int(
            notification_duration_seconds, 1, minimum=1, maximum=30
        )

    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    _log.info("Saved settings to %s", path)
    return path
