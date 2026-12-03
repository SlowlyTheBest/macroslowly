"""Перевірка та встановлення оновлень через GitHub Releases.

Налаштування зберігається у `%APPDATA%\\KeyflowMacro\\update_config.json`,
тому URL репозиторія можна змінити без перезбірки .exe.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

APP_VERSION = "1.0.2"
SETUP_ASSET_NAME = "SlowlyMacroV1-Setup.exe"

DEFAULT_CONFIG: dict[str, Any] = {
    "repo_url": "https://github.com/SlowlyTheBest/macroslowly",
    "include_prerelease": False,
    "asset_name": SETUP_ASSET_NAME,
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
        # v1.0.1 шукала macro_app.exe; тепер оновлення йдуть через інсталятор.
        if str(config.get("asset_name", "")).lower() in ("", "macro_app.exe"):
            config["asset_name"] = SETUP_ASSET_NAME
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


def _pick_asset(assets: list[Any], preferred_name: str = "") -> dict[str, Any] | None:
    """Обирає інсталятор, навіть якщо в релізі є й інші .exe файли."""
    exe_assets = [
        asset
        for asset in assets
        if isinstance(asset, dict)
        and str(asset.get("name", "")).lower().endswith(".exe")
    ]
    if not exe_assets:
        return None

    preferred = (preferred_name or "").strip().lower()
    if preferred:
        for asset in exe_assets:
            if str(asset.get("name", "")).lower() == preferred:
                return asset

    for asset in exe_assets:
        if "setup" in str(asset.get("name", "")).lower():
            return asset

    return exe_assets[0]


def check(
    repo_url: str,
    include_prerelease: bool = False,
    asset_name: str = SETUP_ASSET_NAME,
) -> dict[str, Any]:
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
    if not isinstance(assets, list):
        assets = []
    exe_asset = _pick_asset(assets, asset_name)

    if not exe_asset:
        return {
            "ok": False,
            "status": "error",
            "available": False,
            "error": "У release немає .exe файлу.",
        }

    asset_file = str(exe_asset.get("name", "") or "")
    return {
        "ok": True,
        "status": "ok",
        "available": is_newer(tag),
        "version": tag,
        "notes": notes,
        "download_url": str(exe_asset.get("browser_download_url", "") or ""),
        "asset_name": asset_file,
        "installer": "setup" in asset_file.lower(),
        "current_version": APP_VERSION,
    }


def _launch_hidden(args: list[str], detached: bool = False) -> None:
    """Запускає службовий процес без вікна консолі.

    DETACHED_PROCESS тут не використовуємо: у парі з CREATE_NO_WINDOW
    PowerShell іноді завершується, не виконавши -File.
    """
    _ = detached
    creationflags = 0x08000000  # CREATE_NO_WINDOW
    subprocess.Popen(
        args,
        creationflags=creationflags,
        close_fds=True,
    )


def download(download_url: str, filename: str = "") -> Path:
    """Завантажує оновлення у тимчасову папку під оригінальною назвою."""
    if not download_url.startswith(("http://", "https://")):
        raise ValueError("Некоректне посилання на завантаження.")

    temp_dir = Path(os.environ.get("TEMP", str(Path.home())))
    name = filename or Path(
        urllib.parse.unquote(urllib.parse.urlparse(download_url).path)
    ).name
    name = Path(name).name or "SlowlyMacroV1-Setup.exe"
    if not name.lower().endswith(".exe"):
        name += ".exe"
    target = temp_dir / name
    target.unlink(missing_ok=True)

    request = urllib.request.Request(
        download_url,
        headers={"User-Agent": "SlowlyMacroV1"},
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        with target.open("wb") as handle:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                handle.write(chunk)

    if not target.is_file() or target.stat().st_size == 0:
        raise ValueError("Завантажений файл порожній.")

    return target


def prepare_installer(setup_path: Path) -> Path:
    """
    Запускає інсталятор після виходу програми.

    PowerShell чекає, доки закриється поточний процес, запускає Setup у
    тихому режимі, а потім видаляє тимчасові файли. Сам інсталятор
    перезапускає вже встановлену версію.
    """
    temp_dir = Path(os.environ.get("TEMP", str(Path.home())))
    script = temp_dir / "SlowlyMacroV1_update.ps1"
    pid = os.getpid()
    setup_literal = str(setup_path).replace("'", "''")

    lines = [
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"$targetPid = {pid}",
        "while (Get-Process -Id $targetPid -ErrorAction SilentlyContinue) {",
        "    Start-Sleep -Milliseconds 250",
        "}",
        "Start-Sleep -Milliseconds 700",
        f"$setup = '{setup_literal}'",
        "$setupArgs = @('/SILENT', '/NORESTART', '/CLOSEAPPLICATIONS')",
        "$proc = Start-Process -FilePath $setup -ArgumentList $setupArgs -PassThru",
        "$proc.WaitForExit()",
        "Remove-Item -LiteralPath $setup -Force",
        "Remove-Item -LiteralPath $PSCommandPath -Force",
    ]
    script.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8-sig")
    _launch_hidden(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script),
        ],
        detached=True,
    )
    return script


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
        "chcp 65001 >nul",
        ":wait",
        f'tasklist /FI "PID eq {pid}" | find /I "{pid}" >nul',
        "if errorlevel 1 goto replace",
        "ping -n 2 127.0.0.1 >nul",
        "goto wait",
        ":replace",
        "timeout /t 1 /nobreak >nul",
        f'move /Y "{new_exe}" "{current_exe}"',
        f'start "" "{current_exe}"',
        'del "%~f0"',
    ]
    script.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    _launch_hidden(["cmd.exe", "/c", str(script)])
    return script


def start_update(downloaded: Path) -> str:
    """Запускає інсталятор або старий механізм заміни exe."""
    if "setup" in downloaded.name.lower():
        prepare_installer(downloaded)
        return "installer"
    prepare_replacement(downloaded)
    return "replacement"


def snooze(hours: int = 24) -> dict[str, Any]:
    config = load_config()
    config["snooze_until"] = time.time() + hours * 3600
    return save_config(config)


def is_snoozed() -> bool:
    try:
        return float(load_config().get("snooze_until", 0)) > time.time()
    except Exception:
        return False
