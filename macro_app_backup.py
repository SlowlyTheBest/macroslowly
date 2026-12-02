"""
SlowlyMacroV1 — десктопний макрос клавіш для Windows 11.

Призначення:
    Користувач затискає клавішу-тригер, після заданої затримки програма
    затискає цільову клавішу та утримує її, доки тригер не буде відпущено.

Інтерфейс:
    HTML/CSS/JS (index.html) у вікні pywebview. Python-частина відповідає
    лише за логіку макроса та безпечне завершення роботи.

Встановлення залежностей:
    py -m pip install pywebview keyboard

Запуск:
    py macro_app.py
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import keyboard
import webview


# ============================================================================
# КЛАВІШІ: РОЗБІР, НОРМАЛІЗАЦІЯ ТА ФІЗИЧНІ SCAN-CODE
# ============================================================================

# Відповідність українських літер фізичним клавішам стандартної
# української розкладки Windows до англійських назв клавіш.
UA_TO_LATIN = {
    "й": "q", "ц": "w", "у": "e", "к": "r", "е": "t",
    "н": "y", "г": "u", "ш": "i", "щ": "o", "з": "p",
    "х": "[", "ї": "]",

    "ф": "a", "і": "s", "в": "d", "а": "f", "п": "g",
    "р": "h", "о": "j", "л": "k", "д": "l", "ж": ";",
    "є": "'",

    "я": "z", "ч": "x", "с": "c", "м": "v", "и": "b",
    "т": "n", "ь": "m", "б": ",", "ю": ".", ".": "/",
}

# Кілька зручних українських назв для службових клавіш.
KEY_ALIASES = {
    "пробіл": "space",
    "ентер": "enter",
    "таб": "tab",
    "шифт": "shift",
    "контрол": "ctrl",
    "альт": "alt",
    "есейп": "escape",
    "бекспейс": "backspace",
}

# Дозволяємо запис на кшталт «п / g», «п (g)», «п або g».
_KEY_INPUT_SPLITTER = re.compile(
    r"\s*(?:/|\(|\)|\bабо\b|\bor\b)\s*",
    re.IGNORECASE,
)


def _build_scan_code_names() -> dict[int, str]:
    """
    Створює зворотну відповідність фізичний scan-code -> назва клавіші.

    Використовується для кнопок призначення клавіші в інтерфейсі: коли
    користувач натискає клавішу, треба показати стабільну назву, яку
    потім зможе розібрати parse_key_spec незалежно від розкладки.
    """
    candidates = (
        tuple("abcdefghijklmnopqrstuvwxyz")
        + tuple("0123456789")
        + (
            "space", "enter", "tab", "escape", "backspace",
            "left", "right", "up", "down",
            "home", "end", "page up", "page down",
            "[", "]", ";", "'", ",", ".", "/", "\\", "-", "=", "`",
        )
    )

    names: dict[int, str] = {}
    for name in candidates:
        try:
            codes = keyboard.key_to_scan_codes(name, error_if_missing=False)
        except Exception:
            continue
        for code in codes:
            if 0 < code <= 0xFF and code not in names:
                names[code] = name
    return names


# Назви клавіш для відображення у полі призначення.
_SCAN_CODE_NAMES = _build_scan_code_names()


@dataclass(frozen=True)
class KeySpec:
    """Одна клавіша, описана фізичними scan-code."""

    raw: str
    name: str
    scan_codes: tuple[int, ...]

    @property
    def primary_scan_code(self) -> int:
        return self.scan_codes[0]


def _extract_key_token(raw: str) -> str:
    """Бере першу частину з «п / g», «п (g)» тощо."""
    text = raw.strip()
    if not text:
        raise ValueError("Вкажіть клавішу.")

    parts = [part.strip() for part in _KEY_INPUT_SPLITTER.split(text) if part.strip()]
    if not parts:
        raise ValueError("Вкажіть одну клавішу, наприклад «п / g».")
    return parts[0]


def parse_key_spec(raw: str) -> KeySpec:
    """
    Перетворює текст із поля введення на фізичну клавішу.

    Використовуються саме scan-code, а не назва символу: це дозволяє
    працювати незалежно від поточної розкладки (українська/англійська).
    """
    token = _extract_key_token(raw).lower()
    token = KEY_ALIASES.get(token, token)

    if len(token) == 1:
        token = UA_TO_LATIN.get(token, token)

    try:
        codes = keyboard.key_to_scan_codes(token)
    except Exception as exc:
        raise ValueError(
            f"Не вдалося розпізнати клавішу «{raw.strip()}». "
            "Введіть одну клавішу, наприклад «п / g»."
        ) from exc

    # keyboard іноді додає великі службові коди для поточної розкладки.
    # Для фізичних клавіш достатньо діапазону 1..255.
    physical_codes = tuple(
        dict.fromkeys(code for code in codes if 0 < code <= 0xFF)
    )

    if not physical_codes:
        raise ValueError(
            f"Не вдалося визначити фізичну клавішу для «{raw.strip()}». "
            "Спробуйте іншу клавішу."
        )

    return KeySpec(raw=raw.strip(), name=token, scan_codes=physical_codes)


@dataclass(frozen=True)
class MacroSettings:
    """Перевірена конфігурація одного запуску макроса."""

    trigger: KeySpec
    target: KeySpec
    delay_ms: int

    @classmethod
    def from_strings(
        cls,
        trigger_text: str,
        target_text: str,
        delay_text: str,
    ) -> "MacroSettings":
        trigger = parse_key_spec(trigger_text)
        target = parse_key_spec(target_text)

        # Захист від нескінченного циклу: ціль не може бути тим самим
        # фізичним ключем, що й тригер.
        if set(trigger.scan_codes) & set(target.scan_codes):
            raise ValueError(
                "Клавіша-тригер і цільова клавіша не повинні збігатися."
            )

        try:
            delay_ms = int(str(delay_text).strip())
        except (TypeError, ValueError):
            raise ValueError(
                "Затримка має бути цілим числом мілісекунд."
            ) from None

        if not 0 <= delay_ms <= 30:
            raise ValueError("Затримка має бути від 0 до 30 мс.")

        return cls(trigger=trigger, target=target, delay_ms=delay_ms)


# ============================================================================
# ЛОГІКА МАКРОСА (ПОЗА GUI-ПОТОКОМ)
# ============================================================================

class MacroEngine:
    """
    Глобальне перехоплення та емуляція клавіш.

    Потоки:
        * keyboard.hook виконує callback у власному потоці бібліотеки;
        * затримка виконується в окремому threading.Thread;
        * потік GUI (pywebview) не виконує жодних очікувань і не зависає.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active = False
        self._shutdown = False

        self._settings: MacroSettings | None = None
        self._trigger_codes: frozenset[int] = frozenset()
        self._target_code: int | None = None

        self._trigger_held = False
        self._pressed_codes: set[int] = set()
        self._delay_cancel: threading.Event | None = None
        self._hook_remover: Callable[[], None] | None = None

        # Повідомлення для GUI читаються через JavaScript API.
        # queue.Queue є потокобезпечною, тому це безпечно.
        self._messages: queue.Queue[tuple[str, str]] = queue.Queue()

    # ------------------------------------------------------------------ API

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def start(self, settings: MacroSettings) -> None:
        """Вмикає перехоплення та готує новий сеанс макроса."""
        if not 0 <= settings.delay_ms <= 30:
            raise ValueError("Некоректна затримка.")

        with self._lock:
            if self._shutdown:
                raise RuntimeError("Двигун макроса вже завершено.")
            if self._active:
                raise RuntimeError("Макрос уже активний.")
            if settings.target.primary_scan_code in settings.trigger.scan_codes:
                raise ValueError(
                    "Клавіша-тригер і цільова клавіша не повинні збігатися."
                )

            # Не даємо помилці попереднього сеансу зупинити новий запуск.
            while True:
                try:
                    self._messages.get_nowait()
                except queue.Empty:
                    break

            self._settings = settings
            self._trigger_codes = frozenset(settings.trigger.scan_codes)
            self._target_code = settings.target.primary_scan_code
            self._trigger_held = False
            self._pressed_codes.clear()
            self._active = True

        try:
            remover = keyboard.hook(self._on_key_event, suppress=False)
        except Exception as exc:
            with self._lock:
                self._active = False
                self._settings = None
                self._trigger_codes = frozenset()
                self._target_code = None
            raise RuntimeError(
                f"Не вдалося встановити глобальне перехоплення клавіш: {exc}"
            ) from exc

        with self._lock:
            self._hook_remover = remover

    def stop(self) -> None:
        """Вимикає макрос і безпечно відпускає всі натиснуті ним клавіші."""
        with self._lock:
            self._active = False
            self._trigger_held = False
            self._cancel_delay_locked()
            self._release_pressed_locked()

            remover = self._hook_remover
            self._hook_remover = None

            self._settings = None
            self._trigger_codes = frozenset()
            self._target_code = None

        if remover is not None:
            try:
                remover()
            except Exception as exc:
                self._messages.put(
                    ("error", f"Не вдалося зняти перехоплення клавіш: {exc}")
                )

    def shutdown(self) -> None:
        """Остаточне завершення роботи двигуна (наприклад, при закритті вікна)."""
        self.stop()
        with self._lock:
            self._shutdown = True

    def poll_message(self) -> tuple[str, str] | None:
        """Повертає помилку для GUI або None. Викликається з JavaScript API."""
        try:
            return self._messages.get_nowait()
        except queue.Empty:
            return None

    # -------------------------------------------------------- keyboard hook

    def _on_key_event(self, event: keyboard.KeyboardEvent) -> None:
        """
        Callback глобального хука.

        Виконується в потоці keyboard, тому тут немає звернень до GUI.
        """
        with self._lock:
            if not self._active:
                return
            if event.scan_code not in self._trigger_codes:
                return

            # Реагуємо лише на тригер. По-перше, ціль не може дорівнювати
            # тригеру (це перевіряється при старті), по-друге, події від
            # keyboard.press/release бібліотека сама не передає в hook.
            if event.event_type == keyboard.KEY_DOWN:
                self._on_trigger_down_locked()
            elif event.event_type == keyboard.KEY_UP:
                self._on_trigger_up_locked()

    def _on_trigger_down_locked(self) -> None:
        # Повторні KEY_DOWN від утримання клавіші ігноруємо.
        if self._trigger_held:
            return

        self._trigger_held = True
        self._cancel_delay_locked()

        settings = self._settings
        if settings is None:
            return

        cancel_event = threading.Event()
        self._delay_cancel = cancel_event

        # Окремий потік затримки: потік GUI залишається вільним.
        try:
            threading.Thread(
                target=self._wait_then_press,
                args=(cancel_event, settings.delay_ms / 1000.0),
                name="MacroDelayThread",
                daemon=True,
            ).start()
        except Exception as exc:
            self._fail_locked(
                f"Не вдалося запустити потік затримки: {exc}"
            )

    def _on_trigger_up_locked(self) -> None:
        # Відпускання тригера скасовує очікування та миттєво відпускає ціль.
        self._trigger_held = False
        self._cancel_delay_locked()
        self._release_pressed_locked()

    def _wait_then_press(
        self,
        cancel_event: threading.Event,
        delay_seconds: float,
    ) -> None:
        """Чекає затримку й натискає цільову клавішу, якщо тригер ще затиснутий."""
        if cancel_event.wait(delay_seconds):
            return

        with self._lock:
            # Якщо це вже не актуальний таймер — нічого не робимо.
            if cancel_event is not self._delay_cancel:
                return
            self._delay_cancel = None

            if not self._active or not self._trigger_held:
                return

            code = self._target_code
            if code is None or code in self._pressed_codes:
                return

            # Додаємо заздалегідь, щоб stop() міг прибрати клавішу,
            # навіть якщо keyboard.press завершиться помилкою.
            self._pressed_codes.add(code)
            try:
                keyboard.press(code)
            except Exception as exc:
                self._release_pressed_locked()
                self._fail_locked(
                    f"Не вдалося натиснути цільову клавішу: {exc}"
                )

    # ------------------------------------------------------------- helpers

    def _cancel_delay_locked(self) -> None:
        if self._delay_cancel is not None:
            self._delay_cancel.set()
            self._delay_cancel = None

    def _release_pressed_locked(self) -> None:
        """Відпускає всі клавіші, які натиснула сама програма."""
        for code in tuple(self._pressed_codes):
            try:
                keyboard.release(code)
                self._pressed_codes.discard(code)
            except Exception as exc:
                self._messages.put(
                    ("error", f"Не вдалося відпустити клавішу: {exc}")
                )
                self._fail_locked(
                    "Макрос вимкнено, але клавішу не вдалося відпустити. "
                    "Спробуйте натиснути її вручну."
                )

    def _fail_locked(self, message: str) -> None:
        """Аварійно вимикає макрос і передає текст помилки в GUI."""
        self._active = False
        self._trigger_held = False
        self._cancel_delay_locked()
        self._messages.put(("error", message))


# ============================================================================
# МІСТ МІЖ JAVASCRIPT ТА PYTHON
# ============================================================================

class MacroApi:
    """
    Міст між JavaScript та Python.

    Окрім керування макросом, тут обробляються кнопки власного заголовка,
    призначення клавіш, збереження налаштувань та перемикач мови
    (мова зберігається разом із налаштуваннями). Логіка MacroEngine
    залишається незмінною.
    """

    def __init__(self, engine: MacroEngine) -> None:
        self._engine = engine
        self._lock = threading.Lock()
        self._closing = False
        self._window: object | None = None

        # Стан тимчасового перехоплення клавіші для полів призначення.
        self._capture_remover: Callable[[], None] | None = None
        self._capture_done: threading.Event | None = None

    # ----------------------------------------------------------- lifecycle

    def _bind_window(self, window: object) -> None:
        """Зберігає посилання на вікно pywebview (не відкривається для JS)."""
        with self._lock:
            self._window = window

    def _prepare_close(self) -> None:
        """Готує безпечне закриття: забороняє нові запуски й скасовує захоплення."""
        with self._lock:
            self._closing = True
            self._cancel_capture_locked()

    def _cancel_capture_locked(self) -> None:
        """Знімає тимчасовий хук призначення клавіші, якщо він активний."""
        remover = self._capture_remover
        self._capture_remover = None
        done = self._capture_done
        self._capture_done = None

        if done is not None:
            done.set()
        if remover is not None:
            try:
                remover()
            except Exception:
                pass

    # ------------------------------------------------------- window controls

    def minimize_window(self) -> dict[str, object]:
        """Згортає вікно через власну кнопку заголовка."""
        window = self._window
        if window is not None:
            try:
                window.minimize()  # type: ignore[attr-defined]
            except Exception:
                pass
        return {"ok": True}

    def close_window(self) -> dict[str, object]:
        """Закриває вікно через власну кнопку заголовка."""
        self._prepare_close()
        self._engine.shutdown()

        window = self._window
        if window is not None:
            try:
                window.destroy()  # type: ignore[attr-defined]
            except Exception:
                pass
        return {"ok": True}

    # ------------------------------------------------------------ key capture

    def capture_key(self, slot: str) -> dict[str, object]:
        """
        Чекає наступну натиснуту клавішу та повертає її стабільну назву.

        Викликається кнопкою-полем у правій зоні. Esc скасовує захоплення.
        """
        slot_name = str(slot or "").strip().lower()
        if slot_name not in ("trigger", "target"):
            return {"ok": False, "error": "Невірне поле призначення.", "key": ""}

        with self._lock:
            if self._closing:
                return {
                    "ok": False,
                    "error": "Застосунок завершується.",
                    "key": "",
                }
            if self._engine.active:
                return {
                    "ok": False,
                    "error": "Зупиніть макрос перед призначенням клавіші.",
                    "key": "",
                }

            self._cancel_capture_locked()

            state: dict[str, object] = {"key": "", "cancelled": False}
            done = threading.Event()

            def on_key_event(event: keyboard.KeyboardEvent) -> None:
                if event.event_type != keyboard.KEY_DOWN:
                    return
                code = event.scan_code
                if code in keyboard._modifier_scan_codes:
                    return

                if code == 1:  # Escape — скасування без зміни клавіші.
                    state["cancelled"] = True
                    done.set()
                    return

                state["key"] = _SCAN_CODE_NAMES.get(code, str(code))
                done.set()

            try:
                remover = keyboard.hook(on_key_event, suppress=False)
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"Не вдалося перехопити клавішу: {exc}",
                    "key": "",
                }

            self._capture_remover = remover
            self._capture_done = done

        if not done.wait(6.0):
            with self._lock:
                self._cancel_capture_locked()
            return {
                "ok": False,
                "error": "Час очікування клавіші вийшов.",
                "key": "",
            }

        with self._lock:
            self._cancel_capture_locked()

        if state.get("cancelled"):
            return {"ok": True, "cancelled": True, "key": "", "error": ""}

        return {
            "ok": True,
            "cancelled": False,
            "key": str(state.get("key", "")),
            "error": "",
        }

    # --------------------------------------------------------------- settings

    @staticmethod
    def _settings_path() -> Path:
        """Файл налаштувань у каталозі даних користувача Windows."""
        base = Path(os.environ.get("APPDATA", str(Path.home())))
        return base / "KeyflowMacro" / "settings.json"

    def save_settings(
        self,
        trigger: str,
        target: str,
        delay: str,
        language: str,
        accent: str,
    ) -> dict[str, object]:
        """Зберігає клавіші, затримку, мову та акцентний колір інтерфейсу."""
        accent_name = str(accent or "purple").lower()
        if accent_name not in ("purple", "red", "pink"):
            accent_name = "purple"

        data = {
            "trigger": str(trigger or ""),
            "target": str(target or ""),
            "delay": str(delay if delay is not None else "30"),
            "language": "ru" if str(language).lower() == "ru" else "uk",
            "accent": accent_name,
        }

        try:
            path = self._settings_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            return {"ok": False, "error": f"Не вдалося зберегти: {exc}"}

        return {"ok": True, "error": ""}

    def load_settings(self) -> dict[str, object]:
        """Повертає збережені налаштування або значення за замовчуванням."""
        default = {
            "trigger": "",
            "target": "",
            "delay": "30",
            "language": "uk",
            "accent": "purple",
        }

        try:
            path = self._settings_path()
            if not path.is_file():
                return {"ok": True, "settings": default, "error": ""}

            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("Некоректний формат файлу налаштувань.")

            language = str(raw.get("language", "uk")).lower()
            accent = str(raw.get("accent", "purple")).lower()
            if accent not in ("purple", "red", "pink"):
                accent = "purple"

            settings = {
                "trigger": str(raw.get("trigger", "") or ""),
                "target": str(raw.get("target", "") or ""),
                "delay": str(raw.get("delay", "30") or "30"),
                "language": "ru" if language == "ru" else "uk",
                "accent": accent,
            }
            return {"ok": True, "settings": settings, "error": ""}
        except Exception as exc:
            return {
                "ok": False,
                "settings": default,
                "error": f"Не вдалося завантажити: {exc}",
            }

    # --------------------------------------------------------------- macro API

    def start_macro(
        self,
        trigger: str,
        target: str,
        delay: str,
    ) -> dict[str, object]:
        """Перевіряє налаштування та вмикає макрос."""
        with self._lock:
            if self._closing:
                return {
                    "ok": False,
                    "active": False,
                    "error": "Застосунок завершується.",
                }

            try:
                settings = MacroSettings.from_strings(
                    str(trigger or ""),
                    str(target or ""),
                    str(delay if delay is not None else ""),
                )
                self._engine.start(settings)
            except (ValueError, RuntimeError) as exc:
                return {
                    "ok": False,
                    "active": self._engine.active,
                    "error": str(exc),
                }

            return {"ok": True, "active": True, "error": ""}

    def stop_macro(self) -> dict[str, object]:
        """Вимикає макрос і відпускає всі натиснуті ним клавіші."""
        with self._lock:
            self._engine.stop()
            return {"ok": True, "active": False, "error": ""}

    def get_status(self) -> dict[str, object]:
        """
        Повертає поточний стан для періодичного опитування з JS.

        Якщо двигун повідомив про помилку, макрос аварійно вимикається,
        а текст помилки передається в інтерфейс.
        """
        with self._lock:
            error = ""
            message = self._engine.poll_message()
            if message is not None:
                _kind, text = message
                self._engine.stop()
                error = text

            return {"active": self._engine.active, "error": error}


# ============================================================================
# ЗАПУСК
# ============================================================================

def _resource_path(name: str) -> Path:
    """
    Повертає шлях до ресурсу в режимі розробки та всередині PyInstaller.

    У onefile-збірці PyInstaller розпаковує дані в тимчасову теку
    sys._MEIPASS, тому index.html потрібно шукати саме там.
    """
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / name


def main() -> None:
    engine = MacroEngine()
    api = MacroApi(engine)

    # Страховка на випадок нештатного завершення процесу.
    atexit.register(engine.shutdown)

    index_path = _resource_path("index.html")
    if not index_path.is_file():
        raise FileNotFoundError(
            f"Не знайдено файл інтерфейсу: {index_path}"
        )

    window = webview.create_window(
        "SlowlyMacroV1",
        url=str(index_path),
        js_api=api,
        width=760,
        height=400,
        min_size=(700, 380),
        resizable=True,
        frameless=True,
        easy_drag=False,
        background_color="#0A0A0C",
        text_select=True,
        confirm_close=False,
    )
    if window is None:
        raise RuntimeError("Не вдалося створити вікно pywebview.")

    # Дaemon-вікно з власним заголовком: кнопки згортання/закриття
    # викликають методи API, яким потрібне посилання на window.
    api._bind_window(window)

    def on_closing() -> None:
        """Миттєво звільняє клавіші, щойно користувач закриває вікно."""
        api._prepare_close()
        engine.shutdown()

    window.events.closing += on_closing

    try:
        webview.start(debug=False)
    finally:
        # Додатковий захист: навіть якщо подія closing не встигла
        # виконатися, клавіші та потоки будуть звільнені тут.
        engine.shutdown()


if __name__ == "__main__":
    main()
