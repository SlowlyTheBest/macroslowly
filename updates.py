"""Перевірка та встановлення оновлень через GitHub Releases.

Налаштування зберігається у `%APPDATA%\\KeyflowMacro\\update_config.json`,
тому URL репозиторія можна змінити без перезбірки .exe.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

APP_VERSION = "1.0.1"

DEFAULT_CONFIG: dict[str, Any] = {
    "repo_url": "https://github.com/SlowlyTheBest/macroslowly",
    "include_prerelease": False,
    "asset_name": "macro_app.exe",
    "check_interval_hours": 6,
    "snooze_until": 0,
}

_TAG_VERSION = re.compile(r"\d+(?:\.\d+)+")


def config_path() -> Path:
    base = Path(os.environ.get("APPDATA", str(Path.home())))
    return base / "KeyflowMacro" / "update_config.json"


def load_config() -> dict[str, Any]:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        path.write_text(
            json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return dict(DEFAULT_CONFIG)

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Некоректний формат конфігурації оновлень.")
        config = dict(DEFAULT_CONFIG)
        config.update(raw)
        # Старі/stub-конфігурації автоматично отримують робоче джерело.
        if not is_configured(str(config.get("repo_url", ""))):
            config["repo_url"] = DEFAULT_CONFIG["repo_url"]
        return config
    except Exception:
        return dict(DEFAULT_CONFIG)


def save_config(config: dict[str, Any]) -> dict[str, Any]:
    current = load_config()
    current.update(config)
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(current, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return current


def is_configured(repo_url: str) -> bool:
    value = (repo_url or "").strip().lower()
    return bool(value) and "user/repo" not in value and "example.com" not in value


def api_url(repo_url: str, include_prerelease: bool = False) -> str:
    """Перетворює посилання на GitHub repo у URL GitHub API."""
    value = (repo_url or "").strip().rstrip("/")
    value = re.sub(r"/releases.*$", "", value, flags=re.IGNORECASE)
    match = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", value, re.IGNORECASE)
    if match:
        owner, repo = match.group(1), match.group(2)
        if include_prerelease:
            return f"https://api.github.com/repos/{owner}/{repo}/releases"
        return f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    return value


def version_tuple(text: str) -> tuple[int, ...]:
    match = _TAG_VERSION.search(text or "")
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(0).split("."))


def is_newer(remote: str, current: str = APP_VERSION) -> bool:
    return version_tuple(remote) > version_tuple(current)


def check(repo_url: str, include_prerelease: bool = False) -> dict[str, Any]:
    """Повертає інформацію про доступне оновлення або помилку."""
    if not is_configured(repo_url):
        return {"ok": True, "status": "not_configured", "available": False}

    url = api_url(repo_url, include_prerelease)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "SlowlyMacroV1",
            "Accept": "application/vnd.github+json",
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"ok": False, "status": "error", "available": False, "error": str(exc)}

    release = data[0] if isinstance(data, list) and data else data
    if not isinstance(release, dict):
        return {"ok": False, "status": "error", "available": False, "error": "Немає даних release."}

    tag = str(release.get("tag_name", "") or "")
    note = str(release.get("body", "") or "").strip().splitlines()
    notes = note[0][:160] if note else ""

    assets = release.get("assets") or []
    exe_asset = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        if str(asset.get("name", "")).lower().endswith(".exe"):
            exe_asset = asset
            break

    if not exe_asset:
        return {
            "ok": False,
            "status": "error",
            "available": False,
            "error": "У release немає .exe файлу.",
        }

    return {
        "ok": True,
        "status": "ok",
        "available": is_newer(tag),
        "version": tag,
        "notes": notes,
        "download_url": str(exe_asset.get("browser_download_url", "") or ""),
        "current_version": APP_VERSION,
    }


def download(download_url: str) -> Path:
    """Завантажує новий .exe у тимчасову папку."""
    if not download_url.startswith(("http://", "https://")):
        raise ValueError("Некоректне посилання на завантаження.")

    temp_dir = Path(os.environ.get("TEMP", str(Path.home())))
    target = temp_dir / "SlowlyMacroV1_update.exe"
    request = urllib.request.Request(
        download_url,
        headers={"User-Agent": "SlowlyMacroV1"},
    )

    with urllib.request.urlopen(request, timeout=60) as response:
        payload = response.read()

    if not payload:
        raise ValueError("Завантажений файл порожній.")

    target.write_bytes(payload)
    return target


def prepare_replacement(new_exe: Path) -> Path:
    """Готує .bat, який замінить exe після виходу програми та запустить її."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Самооновлення доступне лише у зібраній версії .exe.")

    current_exe = Path(sys.executable).resolve()
    temp_dir = Path(os.environ.get("TEMP", str(Path.home())))
    script = temp_dir / "SlowlyMacroV1_update.bat"
    pid = os.getpid()

    lines = [
        "@echo off",
        f':wait',
        f'tasklist /FI "PID eq {pid}" | find /I "{pid}" >nul',
        "if errorlevel 1 goto replace",
        "ping -n 2 127.0.0.1 >nul",
        "goto wait",
        ":replace",
        f'timeout /t 1 /nobreak >nul',
        f'move /Y "{new_exe}" "{current_exe}"',
        f'start "" "{current_exe}"',
        f'del "%~f0"',
    ]
    script.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    return script


def snooze(hours: int = 24) -> dict[str, Any]:
    config = load_config()
    config["snooze_until"] = time.time() + hours * 3600
    return save_config(config)


def is_snoozed() -> bool:
    try:
        return float(load_config().get("snooze_until", 0)) > time.time()
    except Exception:
        return False
