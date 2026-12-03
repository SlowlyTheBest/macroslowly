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
import ctypes
import json
import os
import queue
import re
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import keyboard
import webview

from ui_texts import TEXTS
from updates import APP_VERSION, check as check_update_source
from updates import download as download_update_file
from updates import is_snoozed, load_config as load_update_config
from updates import snooze as snooze_update
from updates import save_config as save_update_config
from updates import start_update


# ============================================================================
# ДОДАТКОВІ КНОПКИ МИШІ (X1 / X2, тобто mouse4 / mouse5)
# ============================================================================

VK_XBUTTON1 = 0x05
VK_XBUTTON2 = 0x06
MOUSE4_CODE = 0x1004  # окремий код, який не збігається з фізичними scan-code
MOUSE5_CODE = 0x1005
_MOUSE_CODE_TO_VK = {MOUSE4_CODE: VK_XBUTTON1, MOUSE5_CODE: VK_XBUTTON2}
_MOUSE_CODE_TO_NAME = {MOUSE4_CODE: "mouse4", MOUSE5_CODE: "mouse5"}
_MOUSE_NAME_TO_CODE = {"mouse4": MOUSE4_CODE, "mouse 4": MOUSE4_CODE,
                       "x1": MOUSE4_CODE, "mouse5": MOUSE5_CODE,
                       "mouse 5": MOUSE5_CODE, "x2": MOUSE5_CODE}

INPUT_MOUSE = 0
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
XBUTTON1 = 0x0001
XBUTTON2 = 0x0002


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", wintypes.WPARAM),
    ]


class _KEYBDINPUT_STRUCT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", wintypes.WPARAM),
    ]


class _HARDWAREINPUT_STRUCT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT_STRUCT),
        ("hi", _HARDWAREINPUT_STRUCT),
    ]


class _INPUT_STRUCT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUT_UNION),
    ]


_SEND_INPUT = ctypes.windll.user32.SendInput
_SEND_INPUT.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT_STRUCT), ctypes.c_int]
_SEND_INPUT.restype = wintypes.UINT


def _send_mouse_button(code: int, down: bool) -> None:
    """Надсилає X1 (mouse4) або X2 (mouse5) через Windows SendInput."""
    virtual_key = _MOUSE_CODE_TO_VK.get(code)
    if virtual_key is None:
        raise ValueError("Не відома кнопка миші.")

    mouse = _INPUT_STRUCT(type=INPUT_MOUSE)
    mouse.u.mi.dx = 0
    mouse.u.mi.dy = 0
    mouse.u.mi.mouseData = XBUTTON1 if code == MOUSE4_CODE else XBUTTON2
    mouse.u.mi.dwFlags = MOUSEEVENTF_XDOWN if down else MOUSEEVENTF_XUP
    mouse.u.mi.time = 0
    mouse.u.mi.dwExtraInfo = 0

    sent = _SEND_INPUT(1, ctypes.byref(mouse), ctypes.sizeof(_INPUT_STRUCT))
    if sent != 1:
        raise OSError(f"SendInput не вставив подію кнопки миші (code={code})")


class _MouseWatcher:
    """Один daemon-полінг X1/X2 для призначення та спрацьовування макросів."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._listeners: set[Callable[[int, bool], None]] = set()
        self._previous = {VK_XBUTTON1: False, VK_XBUTTON2: False}
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(
                target=self._run,
                name="MouseButtonWatcher",
                daemon=True,
            )
            self._thread.start()

    def add_listener(self, callback: Callable[[int, bool], None]) -> None:
        self.start()
        with self._lock:
            self._listeners.add(callback)

    def remove_listener(self, callback: Callable[[int, bool], None]) -> None:
        with self._lock:
            self._listeners.discard(callback)

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        while True:
            try:
                for vk, code in ((VK_XBUTTON1, MOUSE4_CODE), (VK_XBUTTON2, MOUSE5_CODE)):
                    pressed = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                    was_pressed = self._previous[vk]
                    self._previous[vk] = pressed

                    if pressed == was_pressed:
                        continue

                    with self._lock:
                        listeners = tuple(self._listeners)
                    for listener in listeners:
                        try:
                            listener(code, pressed)
                        except Exception:
                            pass
            except Exception:
                pass
            time.sleep(0.005)


_MOUSE_WATCHER = _MouseWatcher()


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
_SCAN_CODE_NAMES.update(_MOUSE_CODE_TO_NAME)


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

    mouse_code = _MOUSE_NAME_TO_CODE.get(token)
    if mouse_code is not None:
        return KeySpec(
            raw=raw.strip(),
            name=_MOUSE_CODE_TO_NAME[mouse_code],
            scan_codes=(mouse_code,),
        )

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


@dataclass(frozen=True)
class SequenceSettings:
    """Налаштування другого макроса: одноразовий тригер + послідовність 1→2→1→2."""

    trigger: KeySpec
    first_key: KeySpec
    second_key: KeySpec
    delay_between_ms: int
    delay_before_repeat_ms: int

    @classmethod
    def from_strings(
        cls,
        trigger_text: str,
        first_text: str,
        second_text: str,
        delay_between_text: str,
        delay_before_repeat_text: str,
    ) -> "SequenceSettings":
        trigger = parse_key_spec(trigger_text)
        first_key = parse_key_spec(first_text)
        second_key = parse_key_spec(second_text)

        trigger_codes = set(trigger.scan_codes)
        # Цільові клавіші не можуть збігатися з тригером, щоб не запускати цикл повторно.
        if trigger_codes & set(first_key.scan_codes) or trigger_codes & set(second_key.scan_codes):
            raise ValueError(
                "Клавіша-тригер не повинна збігатися з першою або другою клавішею."
            )

        try:
            delay_between_ms = int(str(delay_between_text).strip())
        except (TypeError, ValueError):
            raise ValueError("Затримка між клавішами має бути цілим числом.") from None
        if not 5 <= delay_between_ms <= 50:
            raise ValueError("Затримка між клавішами має бути від 5 до 50 мс.")

        try:
            delay_before_repeat_ms = int(str(delay_before_repeat_text).strip())
        except (TypeError, ValueError):
            raise ValueError("Затримка перед повтором має бути цілим числом.") from None
        if not 70 <= delay_before_repeat_ms <= 150:
            raise ValueError("Затримка перед повтором має бути від 70 до 150 мс.")

        return cls(
            trigger=trigger,
            first_key=first_key,
            second_key=second_key,
            delay_between_ms=delay_between_ms,
            delay_before_repeat_ms=delay_before_repeat_ms,
        )


# ============================================================================
# ЛОГІКА МАКРОСА (ПОЗА GUI-ПОТОКОМ)
# ============================================================================

class _MacroSlot:
    """Окремий стан одного макроса; жодного спільного глобального active."""

    def __init__(self, mode: str) -> None:
        self.mode = mode  # "hold" | "sequence"
        self.active = False
        self.settings: object | None = None
        self.trigger_codes: frozenset[int] = frozenset()
        self.target_code: int | None = None
        self.delay_seconds: float = 0.0
        self.trigger_held = False
        self.pressed_codes: set[int] = set()
        self.delay_cancel: threading.Event | None = None
        self.sequence_running = False


class MacroEngine:
    """
    Глобальне перехоплення та емуляція клавіш.

    Два макроси працюють одночасно та вмикаються/вимикаються окремо:
        * `hold` — перший макрос: тригер → затиск цілі до відпускання тригера;
        * `sequence` — другий макрос: одноразовий тригер → 1→2→1→2.

    Один `keyboard.hook` розсилає події до обох незалежних слотів.
    `stop(mode)` вимикає лише вибраний макрос; `stop()` вимикає обидва.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._shutdown = False
        self._hold = _MacroSlot("hold")
        self._sequence = _MacroSlot("sequence")
        self._hook_remover: Callable[[], None] | None = None
        self._capture_mode = False
        self._mouse_listener: Callable[[int, bool], None] | None = None

        # Повідомлення для GUI читаються через JavaScript API.
        # queue.Queue є потокобезпечною, тому це безпечно.
        self._messages: queue.Queue[tuple[str, str, str]] = queue.Queue()

    # ------------------------------------------------------------------ API

    @property
    def active(self) -> bool:
        with self._lock:
            return self._hold.active or self._sequence.active

    @property
    def hold_active(self) -> bool:
        with self._lock:
            return self._hold.active

    @property
    def sequence_active(self) -> bool:
        with self._lock:
            return self._sequence.active

    def macro_active(self, name: str) -> bool:
        """Перевіряє активність лише вибраного макроса."""
        with self._lock:
            return self._hold.active if name == "hold" else self._sequence.active

    def set_capture_mode(self, enabled: bool) -> None:
        """На час призначення клавіші/кнопки блокує спрацьовування макросів."""
        with self._lock:
            self._capture_mode = bool(enabled)

    def start(self, settings: MacroSettings) -> None:
        """Вмикає перший макрос, не вимикаючи другий."""
        if not 0 <= settings.delay_ms <= 30:
            raise ValueError("Некоректна затримка.")

        slot = self._hold
        with self._lock:
            if self._shutdown:
                raise RuntimeError("Двигун макроса вже завершено.")
            if slot.active:
                raise RuntimeError("Макрос уже активний.")
            if settings.target.primary_scan_code in settings.trigger.scan_codes:
                raise ValueError(
                    "Клавіша-тригер і цільова клавіша не повинні збігатися."
                )

            slot.settings = settings
            slot.trigger_codes = frozenset(settings.trigger.scan_codes)
            slot.target_code = settings.target.primary_scan_code
            slot.delay_seconds = settings.delay_ms / 1000.0
            slot.trigger_held = False
            slot.pressed_codes.clear()
            slot.delay_cancel = None
            slot.active = True

            try:
                self._ensure_hook_locked()
            except Exception:
                self._stop_slot_locked(slot)
                self._remove_hook_if_inactive_locked()
                raise

    def start_sequence(self, settings: SequenceSettings) -> None:
        """Вмикає другий макрос, не вимикаючи перший."""
        if not 5 <= settings.delay_between_ms <= 50:
            raise ValueError("Некоректна затримка між клавішами.")
        if not 70 <= settings.delay_before_repeat_ms <= 150:
            raise ValueError("Некоректна затримка перед повтором.")

        slot = self._sequence
        with self._lock:
            if self._shutdown:
                raise RuntimeError("Двигун макроса вже завершено.")
            if slot.active:
                raise RuntimeError("Макрос уже активний.")

            trigger_codes = set(settings.trigger.scan_codes)
            if trigger_codes & set(settings.first_key.scan_codes) or trigger_codes & set(settings.second_key.scan_codes):
                raise ValueError(
                    "Клавіша-тригер не повинна збігатися з першою або другою клавішею."
                )

            slot.settings = settings
            slot.trigger_codes = frozenset(settings.trigger.scan_codes)
            slot.target_code = None
            slot.trigger_held = False
            slot.pressed_codes.clear()
            slot.delay_cancel = None
            slot.sequence_running = False
            slot.active = True

            try:
                self._ensure_hook_locked()
            except Exception:
                self._stop_slot_locked(slot)
                self._remove_hook_if_inactive_locked()
                raise

    def stop(self, mode: str | None = None) -> None:
        """Вимикає `hold`, `sequence`, `all` або за замовчуванням обидва."""
        with self._lock:
            selected = self._normalize_mode(mode)

            if selected in ("hold", "all"):
                self._stop_slot_locked(self._hold)
            if selected in ("sequence", "all"):
                self._stop_slot_locked(self._sequence)

            self._remove_hook_if_inactive_locked()

    def shutdown(self) -> None:
        """Остаточне завершення роботи двигуна (наприклад, при закритті вікна)."""
        self.stop()
        with self._lock:
            self._shutdown = True

    def poll_message(self) -> tuple[str, str, str] | None:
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
        Одна подія може запустити/вплинути на обидва макроси незалежно.
        """
        with self._lock:
            if self._capture_mode:
                # Під час призначення нової клавіші/кнопки макроси не спрацьовують.
                return

            for slot in (self._hold, self._sequence):
                if not slot.active:
                    continue
                if event.scan_code not in slot.trigger_codes:
                    continue

                # Реагуємо лише на тригер. Цілі не можуть збігатися з тригером
                # цього слота, а події від keyboard.press/release бібліотека
                # сама не передає в hook.
                if event.event_type == keyboard.KEY_DOWN:
                    self._on_trigger_down_locked(slot)
                elif event.event_type == keyboard.KEY_UP:
                    self._on_trigger_up_locked(slot)

    def _on_mouse_button(self, code: int, down: bool) -> None:
        """Обробляє mouse4 / mouse5 як тригери обох макросів."""
        with self._lock:
            if self._capture_mode:
                return

            for slot in (self._hold, self._sequence):
                if not slot.active:
                    continue
                if code not in slot.trigger_codes:
                    continue

                if down:
                    self._on_trigger_down_locked(slot)
                else:
                    self._on_trigger_up_locked(slot)

    def _on_trigger_down_locked(self, slot: _MacroSlot) -> None:
        if slot.mode == "sequence":
            # Другий макрос не стартує одразу на down, щоб затиснутий
            # тригер не конфліктував із першою клавішею послідовності.
            if not slot.trigger_held:
                slot.trigger_held = True
            return

        # Повторні KEY_DOWN від утримання клавіші ігноруємо.
        if slot.trigger_held:
            return

        slot.trigger_held = True
        self._cancel_delay_locked(slot)

        settings = slot.settings
        if not isinstance(settings, MacroSettings):
            return

        cancel_event = threading.Event()
        slot.delay_cancel = cancel_event

        try:
            threading.Thread(
                target=self._wait_then_press,
                args=(cancel_event, settings.delay_ms / 1000.0, slot),
                name="MacroDelayThread",
                daemon=True,
            ).start()
        except Exception as exc:
            self._fail_locked(slot, f"Не вдалося запустити потік затримки: {exc}")

    def _on_trigger_up_locked(self, slot: _MacroSlot) -> None:
        if slot.mode == "sequence":
            # Одноразовий тригер: запускаємо послідовність саме після
            # відпускання клавіші, і першим рядком скидаємо утримання.
            slot.trigger_held = False
            self._on_sequence_trigger_locked(slot)
            return

        # Відпускання тригера скасовує очікування та миттєво відпускає ціль.
        slot.trigger_held = False
        self._cancel_delay_locked(slot)
        self._release_pressed_locked(slot)

    def _on_sequence_trigger_locked(self, slot: _MacroSlot) -> None:
        """Одноразовий запуск другого макроса в фоновому потоці."""
        if slot.sequence_running:
            return

        settings = slot.settings
        if not isinstance(settings, SequenceSettings):
            return

        self._cancel_delay_locked(slot)
        cancel_event = threading.Event()
        slot.delay_cancel = cancel_event
        slot.sequence_running = True

        try:
            threading.Thread(
                target=self._run_sequence,
                args=(cancel_event, settings, slot),
                name="MacroSequenceThread",
                daemon=True,
            ).start()
        except Exception as exc:
            slot.sequence_running = False
            self._fail_locked(slot, f"Не вдалося запустити потік послідовності: {exc}")

    def _press_code(self, code: int) -> None:
        """Натискає клавішу або кнопку миші mouse4/mouse5."""
        if code in _MOUSE_CODE_TO_VK:
            _send_mouse_button(code, down=True)
        else:
            keyboard.press(code)

    def _release_code(self, code: int) -> None:
        """Відпускає клавішу або кнопку миші mouse4/mouse5."""
        if code in _MOUSE_CODE_TO_VK:
            _send_mouse_button(code, down=False)
        else:
            keyboard.release(code)

    def _wait_then_press(
        self,
        cancel_event: threading.Event,
        delay_seconds: float,
        slot: _MacroSlot,
    ) -> None:
        """Чекає затримку й натискає цільову клавішу, якщо тригер ще затиснутий."""
        if cancel_event.wait(delay_seconds):
            return

        with self._lock:
            if cancel_event is not slot.delay_cancel:
                return
            slot.delay_cancel = None

            if not slot.active or not slot.trigger_held:
                return

            code = slot.target_code
            if code is None or code in slot.pressed_codes:
                return

            # Додаємо заздалегідь, щоб stop() міг прибрати клавішу,
            # навіть якщо keyboard.press завершиться помилкою.
            slot.pressed_codes.add(code)
            try:
                self._press_code(code)
            except Exception as exc:
                self._release_pressed_locked(slot)
                self._fail_locked(slot, f"Не вдалося натиснути цільову клавішу: {exc}")

    def _run_sequence(
        self,
        cancel_event: threading.Event,
        settings: SequenceSettings,
        slot: _MacroSlot,
    ) -> None:
        """Виконує 1→2→1→2: press/release з паузами та миттєве переривання."""
        try:
            first_code = settings.first_key.primary_scan_code
            second_code = settings.second_key.primary_scan_code
            between_seconds = settings.delay_between_ms / 1000.0
            repeat_seconds = settings.delay_before_repeat_ms / 1000.0

            if not self._tap_key(first_code, cancel_event, slot):
                return
            if not self._wait_cancellable(cancel_event, between_seconds):
                return
            if not self._tap_key(second_code, cancel_event, slot):
                return

            if not self._wait_cancellable(cancel_event, repeat_seconds):
                return

            if not self._tap_key(first_code, cancel_event, slot):
                return
            if not self._wait_cancellable(cancel_event, between_seconds):
                return
            if not self._tap_key(second_code, cancel_event, slot):
                return
        except Exception as exc:
            with self._lock:
                self._fail_locked(slot, f"Помилка послідовності: {exc}")
        finally:
            with self._lock:
                self._release_pressed_locked(slot)
                slot.sequence_running = False
                if slot.delay_cancel is cancel_event:
                    slot.delay_cancel = None

    def _tap_key(self, code: int, cancel_event: threading.Event, slot: _MacroSlot) -> bool:
        """Реалістичний tap: press → 18 мс пауза → release, без press_and_release."""
        if cancel_event.is_set():
            return False

        with self._lock:
            if not slot.active or cancel_event.is_set():
                return False

            slot.pressed_codes.add(code)
            try:
                self._press_code(code)
            except Exception as exc:
                self._release_pressed_locked(slot)
                self._fail_locked(slot, f"Не вдалося натиснути клавішу послідовності: {exc}")
                return False

            self._wait_cancellable(cancel_event, 0.018)

            try:
                self._release_code(code)
                slot.pressed_codes.discard(code)
            except Exception as exc:
                self._release_pressed_locked(slot)
                self._fail_locked(slot, f"Не вдалося відпустити клавішу послідовності: {exc}")
                return False

            return not cancel_event.is_set()

    def _wait_cancellable(self, cancel_event: threading.Event, seconds: float) -> bool:
        """Прецизійна пауза з перевіркою скасування на кожній ітерації."""
        if cancel_event.is_set():
            return False
        if seconds <= 0.0:
            return not cancel_event.is_set()

        deadline = time.perf_counter() + seconds
        while not cancel_event.is_set():
            if time.perf_counter() >= deadline:
                return True
        return False

    # ------------------------------------------------------------- helpers

    def _cancel_delay_locked(self, slot: _MacroSlot) -> None:
        if slot.delay_cancel is not None:
            slot.delay_cancel.set()
            slot.delay_cancel = None

    def _release_pressed_locked(self, slot: _MacroSlot) -> None:
        """Відпускає всі клавіші, які натиснула сама програма у цьому слоті."""
        for code in tuple(slot.pressed_codes):
            try:
                self._release_code(code)
                slot.pressed_codes.discard(code)
            except Exception as exc:
                self._messages.put(
                    ("error", f"Не вдалося відпустити клавішу: {exc}", slot.mode)
                )
                self._fail_locked(
                    slot,
                    "Макрос вимкнено, але клавішу не вдалося відпустити. "
                    "Спробуйте натиснути її вручну.",
                )

    def _fail_locked(self, slot: _MacroSlot, message: str) -> None:
        """Аварійно вимикає лише цей макрос і передає текст помилки в GUI."""
        slot.active = False
        slot.trigger_held = False
        slot.sequence_running = False
        self._cancel_delay_locked(slot)
        self._messages.put(("error", message, slot.mode))

    def _stop_slot_locked(self, slot: _MacroSlot) -> None:
        slot.active = False
        slot.trigger_held = False
        slot.sequence_running = False
        self._cancel_delay_locked(slot)
        self._release_pressed_locked(slot)
        slot.settings = None
        slot.trigger_codes = frozenset()
        slot.target_code = None
        slot.delay_seconds = 0.0

    def _ensure_hook_locked(self) -> None:
        """Один глобальний hook на обидва макроси."""
        if self._hook_remover is not None:
            return

        try:
            self._hook_remover = keyboard.hook(self._on_key_event, suppress=False)
        except Exception as exc:
            # Слот, який зараз вмикається, гасить викликач; інший макрос не чіпаємо.
            raise RuntimeError(
                f"Не вдалося встановити глобальне перехоплення клавіш: {exc}"
            ) from exc

        if self._mouse_listener is None:
            self._mouse_listener = self._on_mouse_button
            _MOUSE_WATCHER.add_listener(self._mouse_listener)

    def _remove_hook_if_inactive_locked(self) -> None:
        if self._hold.active or self._sequence.active:
            return

        remover = self._hook_remover
        self._hook_remover = None
        if remover is not None:
            try:
                remover()
            except Exception as exc:
                self._messages.put(
                    ("error", f"Не вдалося зняти перехоплення клавіш: {exc}", "all")
                )

        if self._mouse_listener is not None:
            _MOUSE_WATCHER.remove_listener(self._mouse_listener)
            self._mouse_listener = None

    @staticmethod
    def _normalize_mode(mode: str | None) -> str:
        name = (mode or "all").strip().lower()
        if name in ("hold", "main", "macro", "macro1", "first"):
            return "hold"
        if name in ("sequence", "seq", "macro2", "second"):
            return "sequence"
        return "all"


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
        self._capture_mouse_listener: Callable[[int, bool], None] | None = None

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
        """Знімає тимчасові хуки призначення клавіші/кнопки миші."""
        remover = self._capture_remover
        self._capture_remover = None
        done = self._capture_done
        self._capture_done = None
        mouse_listener = self._capture_mouse_listener
        self._capture_mouse_listener = None

        self._engine.set_capture_mode(False)

        if done is not None:
            done.set()
        if mouse_listener is not None:
            _MOUSE_WATCHER.remove_listener(mouse_listener)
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
        Чекає наступну клавішу або кнопку миші mouse4/mouse5.

        Призначення дозволене, якщо вимкнено лише той макрос, до якого
        належить поле. Інший макрос може продовжувати працювати.
        """
        slot_name = str(slot or "").strip().lower()
        slot_macro = {
            "trigger": "hold",
            "target": "hold",
            "seqtrigger": "sequence",
            "firstkey": "sequence",
            "secondkey": "sequence",
        }.get(slot_name)

        if slot_macro is None:
            return {"ok": False, "error": "Невірне поле призначення.", "key": ""}

        with self._lock:
            if self._closing:
                return {
                    "ok": False,
                    "error": "Застосунок завершується.",
                    "key": "",
                }
            if self._engine.macro_active(slot_macro):
                return {
                    "ok": False,
                    "error": "Зупиніть цей макрос перед призначенням клавіші.",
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

            def on_mouse_button(code: int, down: bool) -> None:
                if not down:
                    return
                name = _MOUSE_CODE_TO_NAME.get(code)
                if name is None:
                    return
                state["key"] = name
                done.set()

            # Поки триває призначення, спрацьовування макросів блокується.
            self._engine.set_capture_mode(True)

            try:
                remover = keyboard.hook(on_key_event, suppress=False)
            except Exception as exc:
                self._engine.set_capture_mode(False)
                return {
                    "ok": False,
                    "error": f"Не вдалося перехопити клавішу: {exc}",
                    "key": "",
                }

            _MOUSE_WATCHER.add_listener(on_mouse_button)

            self._capture_remover = remover
            self._capture_done = done
            self._capture_mouse_listener = on_mouse_button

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
        seq_trigger: str = "",
        first_key: str = "",
        second_key: str = "",
        delay_between_ms: str = "10",
        delay_before_repeat_ms: str = "70",
    ) -> dict[str, object]:
        """Зберігає налаштування обох макросів, мову та акцентний колір."""
        accent_name = str(accent or "purple").lower()
        if accent_name not in ("purple", "red", "pink"):
            accent_name = "purple"

        data = {
            "trigger": str(trigger or ""),
            "target": str(target or ""),
            "delay": str(delay if delay is not None else "30"),
            "seq_trigger": str(seq_trigger or ""),
            "first_key": str(first_key or ""),
            "second_key": str(second_key or ""),
            "delay_between_ms": str(delay_between_ms if delay_between_ms is not None else "10"),
            "delay_before_repeat_ms": str(
                delay_before_repeat_ms if delay_before_repeat_ms is not None else "70"
            ),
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
            "seq_trigger": "",
            "first_key": "",
            "second_key": "",
            "delay_between_ms": "10",
            "delay_before_repeat_ms": "70",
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
                "seq_trigger": str(raw.get("seq_trigger", "") or ""),
                "first_key": str(raw.get("first_key", "") or ""),
                "second_key": str(raw.get("second_key", "") or ""),
                "delay_between_ms": str(
                    raw.get("delay_between_ms", "10") or "10"
                ),
                "delay_before_repeat_ms": str(
                    raw.get("delay_before_repeat_ms", "70") or "70"
                ),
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

    def get_texts(self) -> dict[str, object]:
        """Повертає всі тексти інтерфейсу з ui_texts.py."""
        return {"ok": True, "texts": TEXTS}

    # --------------------------------------------------------------- updates

    def get_update_config(self) -> dict[str, object]:
        """Повертає налаштування джерела оновлень."""
        with self._lock:
            return {"ok": True, "config": load_update_config()}

    def set_update_config(self, repo_url: str) -> dict[str, object]:
        """Зберігає GitHub-репозиторій без перезбірки програми."""
        with self._lock:
            config = save_update_config({"repo_url": str(repo_url or "")})
            return {"ok": True, "config": config}

    def check_update(self) -> dict[str, object]:
        """Перевіряє GitHub Releases на наявність нової версії."""
        with self._lock:
            config = load_update_config()
            repo_url = str(config.get("repo_url", "") or "")
            include_prerelease = bool(config.get("include_prerelease", False))
            asset_name = str(config.get("asset_name", "") or "")

            try:
                result = check_update_source(repo_url, include_prerelease, asset_name)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

            result["snoozed"] = is_snoozed() if result.get("available") else False
            result["current_version"] = APP_VERSION
            return result

    def snooze_update(self) -> dict[str, object]:
        """Відкладає показ повідомлення про оновлення на 24 години."""
        with self._lock:
            snooze_update(24)
            return {"ok": True}

    def download_update(self) -> dict[str, object]:
        """Завантажує інсталятор і запускає його після виходу програми."""
        with self._lock:
            config = load_update_config()
            repo_url = str(config.get("repo_url", "") or "")
            include_prerelease = bool(config.get("include_prerelease", False))
            asset_name = str(config.get("asset_name", "") or "")

            try:
                info = check_update_source(repo_url, include_prerelease, asset_name)
                if not info.get("download_url"):
                    raise ValueError("Немає посилання на завантаження.")

                new_file = download_update_file(
                    str(info["download_url"]),
                    str(info.get("asset_name", "") or ""),
                )
                mode = start_update(new_file)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

            return {"ok": True, "restart_pending": True, "mode": mode}

    def _status_payload(self) -> dict[str, bool]:
        return {
            "active": self._engine.active,
            "hold_active": self._engine.hold_active,
            "sequence_active": self._engine.sequence_active,
        }

    def start_macro(
        self,
        trigger: str,
        target: str,
        delay: str,
    ) -> dict[str, object]:
        """Перевіряє налаштування та вмикає перший макрос, не вимикаючи другий."""
        with self._lock:
            if self._closing:
                return {"ok": False, **self._status_payload(), "error": "Застосунок завершується."}

            try:
                settings = MacroSettings.from_strings(
                    str(trigger or ""),
                    str(target or ""),
                    str(delay if delay is not None else ""),
                )
                self._engine.start(settings)
            except (ValueError, RuntimeError) as exc:
                return {"ok": False, **self._status_payload(), "error": str(exc)}

            return {"ok": True, **self._status_payload(), "error": ""}

    def start_sequence(
        self,
        trigger: str,
        first_key: str,
        second_key: str,
        delay_between_ms: str,
        delay_before_repeat_ms: str,
    ) -> dict[str, object]:
        """Перевіряє налаштування та вмикає другий макрос, не вимикаючи перший."""
        with self._lock:
            if self._closing:
                return {"ok": False, **self._status_payload(), "error": "Застосунок завершується."}

            try:
                settings = SequenceSettings.from_strings(
                    str(trigger or ""),
                    str(first_key or ""),
                    str(second_key or ""),
                    str(delay_between_ms if delay_between_ms is not None else ""),
                    str(delay_before_repeat_ms if delay_before_repeat_ms is not None else ""),
                )
                if not 5 <= settings.delay_between_ms <= 50:
                    raise ValueError("Затримка між клавішами має бути від 5 до 50 мс.")
                if not 70 <= settings.delay_before_repeat_ms <= 150:
                    raise ValueError("Затримка перед повтором має бути від 70 до 150 мс.")
                self._engine.start_sequence(settings)
            except (ValueError, RuntimeError) as exc:
                return {"ok": False, **self._status_payload(), "error": str(exc)}

            return {"ok": True, **self._status_payload(), "error": ""}

    def stop_macro(self, mode: str = "all") -> dict[str, object]:
        """Вимикає `hold`, `sequence`, `all`; за замовчуванням — обидва."""
        with self._lock:
            self._engine.stop(str(mode or "all"))
            return {"ok": True, **self._status_payload(), "error": ""}

    def get_status(self) -> dict[str, object]:
        """
        Повертає поточний стан обох макросів для періодичного опитування з JS.

        Якщо двигун повідомив про помилку, відповідний макрос аварійно
        вимикається окремо, а текст помилки передається в інтерфейс.
        """
        with self._lock:
            error = ""
            message = self._engine.poll_message()
            if message is not None:
                _kind, text, mode = message
                self._engine.stop(mode)
                error = text

            return {**self._status_payload(), "error": error}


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

    # Ставимо вікно точно по центру головного монітора.
    screen = webview.screens[0] if webview.screens else None
    window_x = None
    window_y = None
    if screen is not None:
        window_x = int(screen.x + (screen.width - 760) / 2)
        window_y = int(screen.y + (screen.height - 400) / 2)

    window = webview.create_window(
        TEXTS["app_name"],
        url=str(index_path),
        js_api=api,
        width=760,
        height=400,
        x=window_x,
        y=window_y,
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
