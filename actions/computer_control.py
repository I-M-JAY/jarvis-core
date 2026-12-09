#computer_control.py
import io
import json
import platform
import re
import string
import subprocess
import sys

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}
import time
import random
from pathlib import Path

from core import appidentity, outcome
from core.lazyimport import LazyModule, installed

# pyautogui and pyperclip are imported on first USE, not at launch — see
# core/lazyimport.py for why and for what stays the same. The flags still mean
# "is it installed?" and still answer without importing anything.
_PYAUTOGUI = installed("pyautogui")
_PYPERCLIP = installed("pyperclip")

# Declare per-monitor DPI awareness before pyautogui is ever imported. A
# process gets one answer to this, and pyautogui asks for the WRONG one
# ("system") when it loads; on a 125% or 150% display that puts the screenshot
# and the mouse in different coordinate spaces and every click lands off by the
# scale factor. Qt in the running app has usually already declared the same
# thing, which makes this a no-op - but the tool has to be correct when it is
# imported on its own too (tests, the phone dashboard, a fresh shell).
if platform.system() == "Windows":
    try:
        from core.screenview import ensure_process_dpi_awareness

        ensure_process_dpi_awareness()
    except Exception as _dpi_error:      # never stop a tool loading over this
        print(f"[ComputerControl] DPI awareness unavailable: {_dpi_error}")


def _configure_pyautogui(module) -> None:
    """Settings that used to sit beside the import, run once when it happens."""
    module.FAILSAFE = True
    module.PAUSE    = 0.05


pyautogui = LazyModule("pyautogui", _configure_pyautogui)
pyperclip = LazyModule("pyperclip")

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_BASE         = _base_dir()
_CONFIG_PATH  = _BASE / "config" / "api_keys.json"
_MEMORY_PATH  = _BASE / "memory" / "long_term.json"

def _load_config() -> dict:
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _platform_os() -> str:
    return {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(
        platform.system(), "linux"
    )

def _get_os() -> str:
    return _load_config().get("os_system", _platform_os()).lower()


def _get_api_key() -> str:
    return _load_config().get("gemini_api_key", "")

_SAFE_SCREENSHOT_ROOTS = (
    Path.home(),
)

def _safe_screenshot_path(requested: str | None) -> Path:
    fallback = Path.home() / "Desktop" / "jarvis_screenshot.png"
    if not requested:
        return fallback
    try:
        p = Path(requested).expanduser().resolve()
        for root in _SAFE_SCREENSHOT_ROOTS:
            if p.is_relative_to(root.resolve()):
                p.parent.mkdir(parents=True, exist_ok=True)
                return p
    except Exception:
        pass
    return fallback

def _require_pyautogui():
    """Refuse early, with the sentence that says what to install.

    The import itself is the module `__getattr__`'s job; this stays exactly
    what it was — the check that turns a missing optional dependency into an
    instruction rather than a traceback.
    """
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")


def _require_pyperclip() -> bool:
    """Is the clipboard usable? Returns a bool rather than raising, because
    every caller already has a hotkey fallback written for the case where it
    is not — turning that into an exception would break the path built to
    survive it."""
    return _PYPERCLIP


# ── Native Win32 mouse ───────────────────────────────────────────────────────
# pyautogui moves the pointer with SetCursorPos but fires buttons through
# mouse_event, the pre-Vista call. Applications that read raw input, draw on a
# canvas (Adobe, Topaz, games) or are simply busy routinely ignore it or drop
# it. SendInput is the API Windows itself uses for a real mouse: the event goes
# through the same queue as hardware, which is what makes a click land in every
# application rather than most of them.
#
# Every native call falls back to pyautogui when it is unavailable or fails, so
# macOS, Linux and a Windows session without an interactive desktop keep
# working exactly as before.
_IS_WIN = sys.platform == "win32"

_MOUSEEVENTF_LEFTDOWN   = 0x0002
_MOUSEEVENTF_LEFTUP     = 0x0004
_MOUSEEVENTF_RIGHTDOWN  = 0x0008
_MOUSEEVENTF_RIGHTUP    = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP   = 0x0040
_MOUSEEVENTF_WHEEL      = 0x0800
_MOUSEEVENTF_HWHEEL     = 0x1000

_BUTTON_FLAGS = {
    "left":   (_MOUSEEVENTF_LEFTDOWN,   _MOUSEEVENTF_LEFTUP),
    "right":  (_MOUSEEVENTF_RIGHTDOWN,  _MOUSEEVENTF_RIGHTUP),
    "middle": (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
}

_WIN_INPUT = None


def _win_input():
    """The Win32 input API, built once. Raises on a platform without it.

    Built lazily for the same reason pyautogui is: a launch that never touches
    the mouse should not pay for ctypes structures it will not use.
    """
    global _WIN_INPUT
    if _WIN_INPUT is not None:
        return _WIN_INPUT

    import ctypes
    from ctypes import wintypes

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    class _InputUnion(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        # The union is anonymous, so `inp.mi` reaches it directly — the same
        # layout the Windows headers declare.
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _InputUnion)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD,
                                   ctypes.c_void_p]
    user32.keybd_event.restype = None
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.MapVirtualKeyW.restype = wintypes.UINT

    _WIN_INPUT = {"ctypes": ctypes, "user32": user32, "INPUT": INPUT,
                  "size": ctypes.sizeof(INPUT)}
    return _WIN_INPUT


def _win_send(flags: int, data: int = 0) -> bool:
    """One mouse event. False if Windows refused it."""
    api = _win_input()
    ctypes = api["ctypes"]
    inp = api["INPUT"]()
    inp.type = 0                       # INPUT_MOUSE
    inp.mi.dx = 0
    inp.mi.dy = 0
    inp.mi.mouseData = int(data) & 0xFFFFFFFF   # negative wheel deltas wrap
    inp.mi.dwFlags = int(flags)
    inp.mi.time = 0
    inp.mi.dwExtraInfo = None
    return api["user32"].SendInput(1, ctypes.byref(inp), api["size"]) == 1


_KEYEVENTF_KEYUP = 0x0002
_INPUT_KEYBOARD = 1


def _win_key(vk: int) -> bool:
    """Press and release one virtual-key code through SendInput.

    This is how a media or volume key is delivered: the key never becomes a
    character, so there is no window to focus and no button to find — Windows
    hands the press to whatever owns the media session, in any tab and even when
    the browser is behind another window. keybd_event is the fallback for a
    session where SendInput was refused; pyautogui covers the other platforms.
    """
    api = _win_input()
    ctypes = api["ctypes"]
    try:
        sent = 0
        for flags in (0, _KEYEVENTF_KEYUP):
            inp = api["INPUT"]()
            inp.type = _INPUT_KEYBOARD
            inp.ki.wVk = int(vk) & 0xFFFF
            inp.ki.wScan = 0
            inp.ki.dwFlags = flags
            inp.ki.time = 0
            inp.ki.dwExtraInfo = None
            sent += api["user32"].SendInput(1, ctypes.byref(inp), api["size"])
        if sent == 2:
            return True
    except Exception as e:
        print(f"[ComputerControl] SendInput key failed: {e}")

    try:
        user32 = api["user32"]
        user32.keybd_event(int(vk), 0, 0, None)
        user32.keybd_event(int(vk), 0, _KEYEVENTF_KEYUP, None)
        return True
    except Exception as e:
        print(f"[ComputerControl] keybd_event failed: {e}")
        return False


def _win_cursor() -> tuple[int, int] | None:
    try:
        api = _win_input()
        from ctypes import wintypes
        point = wintypes.POINT()
        if api["user32"].GetCursorPos(api["ctypes"].byref(point)):
            return int(point.x), int(point.y)
    except Exception:
        pass
    return None


def _failsafe_guard() -> None:
    """pyautogui's corner abort, kept for the native path.

    The native calls do not go through pyautogui, so its FAILSAFE check would
    silently stop working. Same rule as before: the pointer parked in the
    top-left corner means stop. This is an abort switch, not a permission check.
    """
    if not _PYAUTOGUI:
        return
    try:
        if not pyautogui.FAILSAFE:
            return
        point = _win_cursor() if _IS_WIN else tuple(pyautogui.position())
        if point and point[0] <= 5 and point[1] <= 5:
            raise RuntimeError(
                "PyAutoGUI fail-safe triggered: the pointer is in the top-left "
                "corner. Move it away and call again.")
    except RuntimeError:
        raise
    except Exception:
        pass


def _win_move(x: int, y: int, duration: float = 0.0) -> None:
    """Put the pointer at (x, y), optionally travelling there visibly."""
    api = _win_input()
    user32 = api["user32"]
    x, y = int(x), int(y)

    if duration and duration > 0:
        start = _win_cursor() or (x, y)
        steps = max(1, min(40, int(duration * 60)))
        for i in range(1, steps + 1):
            t = i / steps
            user32.SetCursorPos(
                int(round(start[0] + (x - start[0]) * t)),
                int(round(start[1] + (y - start[1]) * t)),
            )
            time.sleep(duration / steps)

    if not user32.SetCursorPos(x, y):
        raise OSError("SetCursorPos refused the position")


def _native_move(x, y, duration: float = 0.0) -> bool:
    if not _IS_WIN:
        return False
    try:
        _failsafe_guard()
        _win_move(x, y, duration)
        return True
    except Exception as e:
        print(f"[ComputerControl] native move failed, using pyautogui: {e}")
        return False


def _native_click(x, y, button: str = "left", clicks: int = 1) -> bool:
    if not _IS_WIN:
        return False
    try:
        _failsafe_guard()
        clicks = max(1, min(3, int(clicks)))
        if x is not None and y is not None:
            _win_move(int(x), int(y))
            time.sleep(0.02)
        down, up = _BUTTON_FLAGS.get(str(button).lower(), _BUTTON_FLAGS["left"])
        for i in range(clicks):
            if not _win_send(down):
                raise OSError("SendInput refused the button press")
            time.sleep(0.012)
            if not _win_send(up):
                raise OSError("SendInput refused the button release")
            if i + 1 < clicks:
                # The gap a real double-click has; Windows' own double-click
                # time is ~500 ms and this is comfortably inside it.
                time.sleep(0.07)
        return True
    except Exception as e:
        print(f"[ComputerControl] native click failed, using pyautogui: {e}")
        return False


def _native_scroll(direction: str, amount: int) -> bool:
    if not _IS_WIN:
        return False
    try:
        _failsafe_guard()
        delta = max(1, min(60, int(amount))) * 120
        if direction in ("down", "left"):
            delta = -delta
        flag = (_MOUSEEVENTF_HWHEEL if direction in ("left", "right")
                else _MOUSEEVENTF_WHEEL)
        if not _win_send(flag, delta):
            raise OSError("SendInput refused the wheel event")
        return True
    except Exception as e:
        print(f"[ComputerControl] native scroll failed, using pyautogui: {e}")
        return False


def _native_drag(x1, y1, x2, y2, duration: float = 0.5) -> bool:
    if not _IS_WIN:
        return False
    try:
        _failsafe_guard()
        _win_move(int(x1), int(y1), 0.15)
        time.sleep(0.05)
        if not _win_send(_MOUSEEVENTF_LEFTDOWN):
            raise OSError("SendInput refused the button press")
        time.sleep(0.05)
        # SetCursorPos with the button held is what a real drag does: the
        # application sees a stream of moves between the down and the up.
        _win_move(int(x2), int(y2), max(0.05, float(duration)))
        time.sleep(0.05)
        if not _win_send(_MOUSEEVENTF_LEFTUP):
            raise OSError("SendInput refused the button release")
        return True
    except Exception as e:
        print(f"[ComputerControl] native drag failed, using pyautogui: {e}")
        return False

_FIRST_NAMES = [
    "Alex", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Drew", "Quinn",
    "Avery", "Blake", "Cameron", "Dakota", "Emerson", "Finley", "Harper",
]
_LAST_NAMES = [
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
    "Davis", "Wilson", "Moore", "Taylor", "Anderson", "Thomas", "Jackson",
]
_DOMAINS = ["gmail.com", "yahoo.com", "outlook.com", "proton.me", "mail.com"]


def _random_data(data_type: str) -> str:
    dt = data_type.lower().strip()

    if dt == "first_name":
        return random.choice(_FIRST_NAMES)

    if dt == "last_name":
        return random.choice(_LAST_NAMES)

    if dt == "name":
        return f"{random.choice(_FIRST_NAMES)} {random.choice(_LAST_NAMES)}"

    if dt == "email":
        first = random.choice(_FIRST_NAMES).lower()
        last  = random.choice(_LAST_NAMES).lower()
        num   = random.randint(10, 999)
        return f"{first}.{last}{num}@{random.choice(_DOMAINS)}"

    if dt == "username":
        return f"{random.choice(_FIRST_NAMES).lower()}{random.randint(100, 9999)}"

    if dt == "password":
        chars = string.ascii_letters + string.digits + "!@#$%"
        raw   = (
            random.choice(string.ascii_uppercase)
            + random.choice(string.digits)
            + random.choice("!@#$%")
            + "".join(random.choices(chars, k=9))
        )
        return "".join(random.sample(raw, len(raw)))

    if dt == "phone":
        return f"+1{random.randint(200,999)}{random.randint(1_000_000, 9_999_999)}"

    if dt == "birthday":
        y = random.randint(1980, 2000)
        m = random.randint(1, 12)
        d = random.randint(1, 28)
        return f"{m:02d}/{d:02d}/{y}"

    if dt == "address":
        num    = random.randint(100, 9999)
        street = random.choice(["Main St", "Oak Ave", "Park Blvd", "Elm St", "Cedar Ln"])
        return f"{num} {street}"

    if dt == "zip_code":
        return str(random.randint(10000, 99999))

    if dt == "city":
        return random.choice(["New York", "Los Angeles", "Chicago", "Houston", "Phoenix"])

    return f"random_{data_type}_{random.randint(1000, 9999)}"

def _user_profile() -> dict:
    """Read identity fields from long-term memory."""
    try:
        if _MEMORY_PATH.exists():
            data     = json.loads(_MEMORY_PATH.read_text(encoding="utf-8"))
            identity = data.get("identity", {})
            return {k: v.get("value", "") for k, v in identity.items()}
    except Exception:
        pass
    return {}

def _type(text: str, interval: float = 0.03) -> str:
    _require_pyautogui()
    time.sleep(0.3)
    pyautogui.typewrite(text, interval=interval)
    return f"Typed: {text[:60]}{'…' if len(text) > 60 else ''}"


def _smart_type(text: str, clear_first: bool = True) -> str:
    _require_pyautogui()
    if clear_first:
        _clear_field()
        time.sleep(0.1)

    if len(text) > 20 and _require_pyperclip():
        pyperclip.copy(text)
        time.sleep(0.1)
        paste_key = "command" if _get_os() == "mac" else "ctrl"
        pyautogui.hotkey(paste_key, "v")
        return f"Smart-typed (clipboard): {text[:60]}{'…' if len(text) > 60 else ''}"

    pyautogui.typewrite(text, interval=0.04)
    return f"Smart-typed: {text[:60]}{'…' if len(text) > 60 else ''}"


def _click(x=None, y=None, button: str = "left", clicks: int = 1) -> str:
    # SendInput first: it is the queue Windows gives a real mouse, so the click
    # lands in canvas apps and system windows that drop mouse_event.
    if _native_click(x, y, button=button, clicks=clicks):
        if x is not None and y is not None:
            return f"{'Double-c' if clicks == 2 else 'C'}licked ({x}, {y}) [{button}]"
        return f"Clicked at current position [{button}]"

    _require_pyautogui()
    if x is not None and y is not None:
        pyautogui.click(x, y, button=button, clicks=clicks)
        return f"{'Double-c' if clicks == 2 else 'C'}licked ({x}, {y}) [{button}]"
    pyautogui.click(button=button, clicks=clicks)
    return f"Clicked at current position [{button}]"


# ── Media and volume keys ────────────────────────────────────────────────────
# The one keyboard action that must not go through a window at all. A media key
# is a virtual key code Windows routes to the system media session, so the
# browser does not need focus, the tab does not need to be in front and there is
# no button to find: "play" lands on YouTube Music while the user is looking at
# something else. Running a PowerShell command to start music is both slower and
# wrong; these keys are the mechanism the hardware itself uses.
#
# The pyautogui name beside each code is the same key on macOS and Linux, which
# is what that call is for.
_MEDIA_VK = {
    "media_play_pause": (0xB3, "playpause"),
    "media_next": (0xB0, "nexttrack"),
    "media_prev": (0xB1, "prevtrack"),
    "volume_up": (0xAF, "volumeup"),
    "volume_down": (0xAE, "volumedown"),
    "volume_mute": (0xAD, "volumemute"),
}

# Ordinary words a person (or a model) uses for the same six keys.
_MEDIA_ALIASES = {
    "play": "media_play_pause",
    "pause": "media_play_pause",
    "toggle_play": "media_play_pause",
    "play_pause": "media_play_pause",
    "playpause": "media_play_pause",
    "resume": "media_play_pause",
    "next": "media_next",
    "next_track": "media_next",
    "nexttrack": "media_next",
    "skip": "media_next",
    "media_next_track": "media_next",
    "prev": "media_prev",
    "previous": "media_prev",
    "previous_track": "media_prev",
    "prevtrack": "media_prev",
    "media_prev_track": "media_prev",
    "volumeup": "volume_up",
    "vol_up": "volume_up",
    "louder": "volume_up",
    "volumedown": "volume_down",
    "vol_down": "volume_down",
    "quieter": "volume_down",
    "mute": "volume_mute",
    "unmute": "volume_mute",
    "volumemute": "volume_mute",
    "toggle_mute": "volume_mute",
}


def _norm_key_name(key: str) -> str:
    return (str(key or "").strip().lower()
            .replace("-", "_").replace(" ", "_")
            .replace("/", "_").replace(".", "_"))


def _media_key(key: str) -> str | None:
    """The canonical media key this name means, or None for an ordinary key."""
    name = _norm_key_name(key)
    if not name:
        return None
    if name in _MEDIA_VK:
        return name
    return _MEDIA_ALIASES.get(name)


def _hotkey(*keys) -> str:
    _require_pyautogui()
    pyautogui.hotkey(*keys)
    return f"Hotkey: {'+'.join(keys)}"


def _press(key: str) -> str:
    raw = str(key or "").strip()
    canonical = _media_key(raw)
    if canonical:
        vk, pyautogui_name = _MEDIA_VK[canonical]
        if _IS_WIN and _win_key(vk):
            print(f"[ComputerControl] media key {canonical} (VK 0x{vk:02X})")
            return (f"Pressed {canonical.replace('_', ' ')} "
                    f"(VK 0x{vk:02X}, global)")
        # No Win32 keyboard (macOS/Linux): pyautogui names the same keys.
        _require_pyautogui()
        pyautogui.press(pyautogui_name)
        return f"Pressed {canonical.replace('_', ' ')}"

    _require_pyautogui()
    pyautogui.press(raw or "enter")
    return f"Pressed: {raw}"


def _scroll(direction: str = "down", amount: int = 3) -> str:
    amount = max(1, min(60, abs(int(amount))))
    if _native_scroll(direction, amount):
        return f"Scrolled {direction} ×{amount}"

    _require_pyautogui()
    vertical   = direction in ("up", "down")
    # `amount` is wheel notches. pyautogui counts 1/120 of a notch on Windows and
    # whole notches elsewhere, so "scroll 3" moved the page by nothing on Windows.
    units      = amount * 120 if sys.platform == "win32" else amount
    clicks     = units if direction in ("up", "right") else -units
    pyautogui.scroll(clicks) if vertical else pyautogui.hscroll(clicks)
    return f"Scrolled {direction} ×{amount}"


def _move(x: int, y: int, duration: float = 0.3) -> str:
    if _native_move(x, y, duration):
        return f"Mouse → ({x}, {y})"

    _require_pyautogui()
    pyautogui.moveTo(x, y, duration=duration)
    return f"Mouse → ({x}, {y})"


def _drag(x1: int, y1: int, x2: int, y2: int, duration: float = 0.5) -> str:
    if _native_drag(x1, y1, x2, y2, duration):
        return f"Dragged ({x1},{y1}) → ({x2},{y2})"

    _require_pyautogui()
    pyautogui.moveTo(x1, y1, duration=0.2)
    pyautogui.dragTo(x2, y2, duration=duration, button="left")
    return f"Dragged ({x1},{y1}) → ({x2},{y2})"


def _clipboard_get() -> str:
    if _require_pyperclip():
        return pyperclip.paste()
    _hotkey("ctrl", "c")
    time.sleep(0.2)
    return "(copied — pyperclip unavailable for read)"


def _clipboard_paste(text: str) -> str:
    if _require_pyperclip():
        pyperclip.copy(text)
        time.sleep(0.1)
        _require_pyautogui()
        paste_key = "command" if _get_os() == "mac" else "ctrl"
        pyautogui.hotkey(paste_key, "v")
        return f"Pasted: {text[:60]}{'…' if len(text) > 60 else ''}"
    return "pyperclip not available"


def _screenshot(save_path: str | None = None) -> str:
    _require_pyautogui()
    path = _safe_screenshot_path(save_path)
    img  = pyautogui.screenshot()
    img.save(str(path))
    return f"Screenshot saved: {path}"


def _clear_field() -> str:
    _require_pyautogui()
    select_key = "command" if _get_os() == "mac" else "ctrl"
    pyautogui.hotkey(select_key, "a")
    time.sleep(0.1)
    pyautogui.press("delete")
    return "Field cleared"

def _focus_window(title: str) -> str:
    os_name = _get_os()

    if os_name == "windows":
        try:
            script = f'(New-Object -ComObject WScript.Shell).AppActivate("{title}")'
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, timeout=5, **_WIN_HIDE,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except Exception as e:
            return f"focus_window (Windows) failed: {e}"

    if os_name == "mac":
        script = (
            f'tell application "System Events" to '
            f'set frontmost of (first process whose name contains "{title}") to true'
        )
        try:
            subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except Exception as e:
            return f"focus_window (macOS) failed: {e}"

    if os_name == "linux":
        try:
            result = subprocess.run(
                ["wmctrl", "-a", title],
                capture_output=True, timeout=5,
            )
            if result.returncode == 0:
                time.sleep(0.3)
                return f"Focused window: {title}"
        except FileNotFoundError:
            pass
        try:
            result = subprocess.run(
                ["xdotool", "search", "--name", title, "windowactivate"],
                capture_output=True, timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except FileNotFoundError:
            return "focus_window (Linux) requires wmctrl or xdotool"
        except Exception as e:
            return f"focus_window (Linux) failed: {e}"

    return f"focus_window: unknown OS '{os_name}'"

def _close_app(app_name: str, confirmed_index: int | None = None) -> str:
    """Close the application the user named — that one, and never this one.

    THE BUG THIS REPLACES
        `computer_settings.close_app` was two lines:

            if _OS == "Darwin": pyautogui.hotkey("command", "q")
            else:               pyautogui.hotkey("alt", "f4")

        No target. It sent Alt+F4 to whatever window had focus, and while
        somebody is talking to the assistant the window with focus is very
        often the assistant — which is why people reported that asking it to
        close an app closed JARVIS itself. It also returned nothing at all, so
        the model announced a success it had no information about.

        The keystroke is not fixable by aiming it better. "The focused window"
        is the wrong idea: the user named an application, so the application is
        what should be found and asked to close.

    HOW THIS ONE BEHAVES
        * The name is matched against what is actually RUNNING — no list of
          applications, so anything on any machine in any country works.
        * The assistant's own process tree is never a candidate. When the only
          thing matching is the assistant, that is said out loud rather than
          obeyed.
        * Two equally good matches is a question, not a coin toss. Closing the
          wrong window loses somebody's unsaved work.
        * It asks politely — WM_CLOSE on Windows, SIGTERM elsewhere — so an
          application with unsaved changes gets to say so, and it NEVER
          escalates to a kill.
        * It then checks whether the process is gone, and answers `done` only
          if it is.
    """
    app_name = (app_name or "").strip()
    if not app_name:
        return outcome.failed("close_app", "no application name was given")

    if not appidentity._PSUTIL:
        return outcome.failed(
            "close_app",
            "psutil is not installed, so running applications cannot be found "
            "- run: pip install psutil",
            app=app_name,
        )

    matches = appidentity.running(app_name)

    if not matches:
        # Nothing, or nothing that is not us. Telling those two apart matters:
        # "it is not running" and "the only thing by that name is me" need
        # completely different sentences.
        including_self = appidentity.running(app_name, include_self=True)
        if any(m.is_self for m in including_self):
            return outcome.failed(
                "close_app",
                "the only thing matching that name is the assistant itself, "
                "and it will not close itself - if the user really wants the "
                "assistant closed they should close its window themselves",
                app=app_name,
            )
        return outcome.failed(
            "close_app",
            "no running application matches that name - it may already be "
            "closed, or be running under a different name",
            app=app_name,
        )

    # Group by process NAME, because twenty `opera.exe` are one application
    # with nineteen helpers, not twenty applications — and closing "Opera"
    # means all of them. `matches` is already best-first, so insertion order
    # here ranks the groups.
    by_name: dict[str, list] = {}
    for match in matches:
        by_name.setdefault(match.label, []).append(match)

    ranked = list(by_name.items())          # [(name, [matches...]), ...]
    target_name, group = ranked[0]

    # Two DIFFERENT applications that answer equally well is a question, not a
    # coin toss. Only when they tie: "discord" beating "discordcanary" on an
    # exact match is a clear winner and interrupting the user to confirm it
    # would be the assistant refusing to do an unambiguous thing.
    if len(ranked) > 1 and not confirmed_index:
        best_score = group[0].score
        tied = [name for name, ms in ranked if ms[0].score == best_score]
        if len(tied) > 1:
            return outcome.ask(
                "close_app",
                f"more than one application matches '{app_name}' equally well: "
                f"{', '.join(tied[:4])} - which one should be closed?",
                app=app_name, candidates=len(tied),
            )
        print(f"[ComputerControl] close_app: '{app_name}' -> {target_name} "
              f"(also matched: {', '.join(n for n, _ in ranked[1:5])})")

    closed, still_open, reason = 0, 0, ""
    for match in group:
        gone, detail = appidentity.request_close(match)
        if gone:
            closed += 1
        else:
            still_open += 1
            reason = reason or detail

    if closed and not still_open:
        return outcome.done(
            "close_app", app=app_name, closed=target_name,
            processes=closed, verified=True,
        )

    if closed and still_open:
        # Partly gone. Common and benign for multi-process applications: the
        # window is shut and a background helper is taking its time. Said as
        # `unverified` because that is exactly what it is.
        return outcome.unverified(
            "close_app",
            f"{closed} of {closed + still_open} processes closed; the rest are "
            f"still running - {reason}",
            app=app_name, closed=target_name,
        )

    return outcome.failed(
        "close_app", reason or "the application did not close",
        app=app_name, matched=target_name,
    )


# The vision ladder, strongest brain first. Grounding a click is the one place
# where a weak model is paid for twice: a lite guess moves the mouse to the
# wrong pixel, and finding out costs a retry that the larger model would have
# avoided. A pro model reads a page's structure noticeably better than a lite
# one, so it leads; the lite pair stays at the bottom of the ladder so a
# quota-exhausted or unavailable rung still gets an answer instead of failing.
#
# A rung that answers 404 ("no longer available to new users" — measured for the
# 2.5 family on this key) or 429 is skipped inside _vision_box / _vision_text
# and the next one takes over, so the order is a preference, not a dependency.
_VISION_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-2.5-flash",
    "gemini-3.5-flash",
    "gemini-flash-latest",
    "gemini-2.5-pro",
    "gemini-2.5-flash-lite",
)

# A target narrower or shorter than this fraction of the frame is "small" and
# gets a second, zoomed look. Buttons and menu items are usually well under it;
# a whole panel is not, and re-asking about a panel only adds a round trip.
_SMALL_TARGET_FRAC = 0.18
# Half-size of the native-resolution crop taken around the first box.
_REFINE_HALF = 150          # 300×300


def _vision_box(image_bytes: bytes, prompt: str) -> tuple[float, float, float, float] | None:
    """Ask a vision model for one box, as (ymin, xmin, ymax, xmax) on 0–1000.

    Bounding boxes are asked for rather than a single point because a model is
    markedly better at enclosing an object than at naming its centre: the box
    has four edges to be checked against the picture, the point has none. The
    caller turns the box into the point it clicks.

    Returns None when nothing was found or every model failed.
    """
    api_key = _get_api_key()
    if not api_key:
        return None

    try:
        from google import genai
        from google.genai import types as gtypes
    except Exception as e:
        print(f"[ComputerControl] vision unavailable: {e}")
        return None

    try:
        client = genai.Client(api_key=api_key)
    except Exception as e:
        print(f"[ComputerControl] vision client failed: {e}")
        return None

    for model_name in _VISION_MODELS:
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=[
                    gtypes.Part.from_bytes(data=image_bytes, mime_type="image/png"),
                    prompt,
                ],
            )
            text = (resp.text or "").strip()
        except Exception as inner_e:
            print(f"[ComputerControl] {model_name} fallback: {inner_e}")
            continue

        if not text:
            continue
        if "NOT_FOUND" in text.upper() or "NOT FOUND" in text.upper():
            return None

        nums = re.findall(r"-?\d+(?:\.\d+)?", text)
        if len(nums) < 4:
            print(f"[ComputerControl] {model_name} gave no box: {text[:80]!r}")
            continue

        ymin, xmin, ymax, xmax = (float(n) for n in nums[:4])
        # Some models answer 0–1 instead of 0–1000. A box that fits inside the
        # unit square is that, and it is cheap to recognise.
        if max(ymin, xmin, ymax, xmax) <= 1.5:
            ymin, xmin, ymax, xmax = (v * 1000.0 for v in (ymin, xmin, ymax, xmax))
        # Order the edges rather than trusting the order given.
        ymin, ymax = min(ymin, ymax), max(ymin, ymax)
        xmin, xmax = min(xmin, xmax), max(xmin, xmax)
        if not all(-1.0 <= v <= 1001.0 for v in (ymin, xmin, ymax, xmax)):
            continue
        return (ymin, xmin, ymax, xmax)

    return None


def _vision_text(image_bytes: bytes, prompt: str) -> str:
    """Ask a vision model for a short text answer. "" when nothing came back.

    Same ladder as _vision_box — strongest model first, lite only when the
    better rungs fail — but the answer is returned as written, because a tag
    number is not a rectangle and has nothing to parse.
    """
    api_key = _get_api_key()
    if not api_key:
        return ""

    try:
        from google import genai
        from google.genai import types as gtypes
    except Exception as e:
        print(f"[ComputerControl] vision unavailable: {e}")
        return ""

    try:
        client = genai.Client(api_key=api_key)
    except Exception as e:
        print(f"[ComputerControl] vision client failed: {e}")
        return ""

    for model_name in _VISION_MODELS:
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=[
                    gtypes.Part.from_bytes(data=image_bytes, mime_type="image/png"),
                    prompt,
                ],
            )
            text = (resp.text or "").strip()
        except Exception as inner_e:
            print(f"[ComputerControl] {model_name} fallback: {inner_e}")
            continue
        if text:
            return text

    return ""


def _png_bytes(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _grid_overlay(img, *, min_width: int = 700):
    """A copy of `img` with a 0–1000 ruler drawn on it.

    Asking a vision model for "a box on a 0 to 1000 scale" makes it estimate
    where a line it cannot see would fall. Drawing the lines removes the
    estimate: the model can count squares from the nearest labelled edge, which
    is the difference between a box that covers the button and one that covers
    the toolbar it sits in.

    The ruler is thin and semi-transparent so it marks the picture without
    hiding it. A crop smaller than `min_width` is enlarged first, because 11 px
    labels on a 300 px image are not text, they are noise.
    """
    from PIL import Image, ImageDraw, ImageFont

    base = img.convert("RGB")
    if base.width < min_width:
        scale = min_width / float(base.width)
        base = base.resize(
            (min_width, max(1, int(round(base.height * scale)))), Image.LANCZOS)

    w, h = base.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    size = max(11, int(round(w / 70.0)))
    try:
        font = ImageFont.load_default(size=size)
    except Exception:
        font = ImageFont.load_default()

    ruler = (255, 45, 45, 80)
    for i in range(1, 10):
        gx = int(round(i * w / 10.0))
        gy = int(round(i * h / 10.0))
        draw.line([(gx, 0), (gx, h)], fill=ruler, width=1)
        draw.line([(0, gy), (w, gy)], fill=ruler, width=1)
    draw.rectangle([(0, 0), (w - 1, h - 1)], outline=(255, 45, 45, 170), width=2)

    pad = 3
    ink = (255, 232, 120, 255)
    plate = (0, 0, 0, 160)
    y_plate = int(draw.textlength("000", font=font)) + 2 * pad
    for i in range(0, 10):
        value = i * 100
        label = str(value)

        # X: numbers along the top edge.
        gx = int(round(i * w / 10.0))
        tw = int(draw.textlength(label, font=font))
        tx = min(max(1, gx + 2), max(1, w - tw - 2))
        draw.rectangle([(tx - pad, 1), (tx + tw + pad, size + 2 * pad)], fill=plate)
        draw.text((tx, pad), label, font=font, fill=ink)

        # Y: numbers down the left edge, starting at 100 so the corner label
        # does not sit on top of the x=0 one.
        if i == 0:
            continue
        gy = int(round(i * h / 10.0))
        ty = min(max(1, gy + 2), max(1, h - size - 2))
        draw.rectangle([(1, ty - pad), (y_plate, ty + size + pad)], fill=plate)
        draw.text((pad + 1, ty), label, font=font, fill=ink)

    return Image.alpha_composite(base.convert("RGBA"), overlay).convert("RGB")


# ── Set-of-Mark ──────────────────────────────────────────────────────────────
# A model asked "where is the Send button" on a 1920×1080 screenshot is being
# asked to express a location it can only estimate, and the estimate is then
# multiplied by the screen size into a click. Numbering the candidates removes
# the estimate: the model's job becomes "which of these is it" — a choice among
# visible, bounded options — and the coordinates then come from the rectangle
# that was drawn, which is exact and already in mouse units.
#
# Two sources feed it, because they fail in opposite places. The accessibility
# tree knows named controls and their exact rectangles but knows nothing about a
# canvas or a custom web control; edge detection sees every drawn button but not
# what it says. Tagged together, one picture covers both.
_SOM_MAX_LABELLED = 34         # named controls — the best candidates
_SOM_MAX_ICONS = 12            # unnamed buttons: real targets, no text to match
_SOM_MAX_READABLE = 6          # named labels/icons that may sit inside a control
_SOM_CONTOUR_LIMIT = 25        # from the picture
_SOM_MIN_BOX = 7               # logical px; a smaller target cannot be clicked
_SOM_NESTED_OVERLAP = 0.75     # a box this contained is the same target
_HAS_CV2 = installed("cv2")


def _som_overlap(a, b) -> float:
    """How much of the SMALLER rectangle the other covers, 0..1."""
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    if not ix or not iy:
        return 0.0
    smaller = min((a[2] - a[0]) * (a[3] - a[1]),
                  (b[2] - b[0]) * (b[3] - b[1]))
    return (ix * iy) / float(smaller) if smaller > 0 else 0.0


def _som_uia_boxes(view, sw: int, sh: int) -> list[dict]:
    """Candidate rectangles from the accessibility tree, in logical pixels.

    Interactable controls come first and containers never come at all: a
    group's centre is the middle of the page, and tagging it would invite the
    model to pick a spot that happens to be under whatever is there.
    """
    from core import screenview

    labelled: list[tuple[tuple, str, str]] = []
    icons: list[tuple[tuple, str, str]] = []
    readable: list[tuple[tuple, str, str]] = []
    for el in getattr(view, "elements", ()) or ():
        try:
            if not el.enabled:
                continue
            # Element.rect is (left, top, WIDTH, HEIGHT), not an opposite corner.
            left, top, width, height = el.rect
            if width < _SOM_MIN_BOX or height < _SOM_MIN_BOX:
                continue
            right, bottom = left + width, top + height
            if left >= sw or top >= sh or right <= 0 or bottom <= 0:
                continue
            if width * height > 0.6 * sw * sh:
                continue
            if el.role in (screenview.ROLE_WINDOW, screenview.ROLE_GROUP,
                           screenview.ROLE_MENU, screenview.ROLE_TOOLBAR,
                           screenview.ROLE_LIST, screenview.ROLE_TABLE,
                           screenview.ROLE_TREE, screenview.ROLE_SCROLLBAR):
                continue
            rect = (max(0, left), max(0, top), min(sw, right), min(sh, bottom))
            if el.interactable:
                # A named control is the strongest candidate there is: the model
                # can match the words as well as the picture. An unnamed button
                # is a real target too — that is what an icon is — but there are
                # dozens of them and they look alike, so only a few go in.
                (labelled if el.name else icons).append(
                    (rect, el.label, el.role))
            elif el.name:
                # A named label or icon is not clickable itself, but it is often
                # the only handle the tree gives on a control drawn inside it.
                readable.append((rect, el.label, el.role))
        except Exception:
            continue

    def by_size(items):
        return sorted(items, key=lambda it: (it[0][2] - it[0][0]) *
                      (it[0][3] - it[0][1]))

    kept: list[dict] = []
    for group, cap in ((labelled, _SOM_MAX_LABELLED),
                       (icons, _SOM_MAX_ICONS),
                       (readable, _SOM_MAX_READABLE)):
        added = 0
        for rect, label, role in by_size(group):
            if added >= cap:
                break
            if any(_som_overlap(rect, k["rect"]) >= _SOM_NESTED_OVERLAP
                   for k in kept):
                continue
            kept.append({"rect": rect, "label": label, "role": role,
                         "why": "uia"})
            added += 1
    return kept


def _som_contour_cv2(img, sw: int, sh: int, scale: float) -> list[tuple]:
    """Button-shaped rectangles from edge contours, in logical pixels."""
    import cv2
    import numpy as np

    iw, ih = img.size
    gray = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 40, 120)
    kernel = np.ones((3, 3), np.uint8)
    edges = cv2.dilate(edges, kernel, iterations=1)
    # Close the gaps along a rounded border so a button comes back as one shape
    # rather than four sides.
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

    minimum = max(_SOM_MIN_BOX, 16) * scale
    out = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w < minimum or h < minimum:
            continue
        if w > iw * 0.5 or h > ih * 0.5:
            continue                      # a panel, not a control
        aspect = w / float(h)
        if aspect < 0.12 or aspect > 9.0:
            continue                      # a rule or a sidebar divider
        if cv2.contourArea(contour) / float(w * h) < 0.35:
            continue                      # an L or a diagonal, not a shape
        out.append((x / scale, y / scale, (x + w) / scale, (y + h) / scale))
    # Keep the LARGEST shapes before numbering: an ascending list truncated to
    # the cap is a list of glyph-sized specks with every real button cut off.
    out.sort(key=lambda r: (r[2] - r[0]) * (r[3] - r[1]), reverse=True)
    out = out[: _SOM_CONTOUR_LIMIT * 2]
    out.sort(key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
    return out


def _som_contour_pil(img, sw: int, sh: int, scale: float) -> list[tuple]:
    """The same, without OpenCV: edge density per cell, then joined cells.

    Coarser than contours — a cell is about 24 screen pixels — but it finds the
    drawn buttons and icons that the accessibility tree cannot name, which is
    the whole point of this source.
    """
    from PIL import ImageFilter

    iw, ih = img.size
    cell = max(12, int(round(24 * scale)))
    cols, rows = max(1, iw // cell), max(1, ih // cell)
    small = img.convert("L").filter(ImageFilter.FIND_EDGES).resize(
        (cols, rows), Image.BOX)
    pixel = small.load()
    values = [pixel[x, y] for y in range(rows) for x in range(cols)]
    mean = sum(values) / float(len(values))
    spread = (sum((v - mean) ** 2 for v in values) / float(len(values))) ** 0.5
    threshold = max(8.0, mean + 1.3 * spread)

    marked = [[pixel[x, y] > threshold for x in range(cols)]
              for y in range(rows)]
    seen = [[False] * cols for _ in range(rows)]
    out = []
    for y in range(rows):
        for x in range(cols):
            if not marked[y][x] or seen[y][x]:
                continue
            stack = [(x, y)]
            seen[y][x] = True
            x0 = x1 = x
            y0 = y1 = y
            while stack:
                cx, cy = stack.pop()
                x0, x1 = min(x0, cx), max(x1, cx)
                y0, y1 = min(y0, cy), max(y1, cy)
                for nx, ny in ((cx - 1, cy), (cx + 1, cy),
                               (cx, cy - 1), (cx, cy + 1)):
                    if (0 <= nx < cols and 0 <= ny < rows
                            and marked[ny][nx] and not seen[ny][nx]):
                        seen[ny][nx] = True
                        stack.append((nx, ny))
            cells_w, cells_h = x1 - x0 + 1, y1 - y0 + 1
            if cells_w < 2 or cells_h < 2:
                continue
            if cells_w * cells_h > cols * rows * 0.5:
                continue
            out.append((x0 * cell / scale, y0 * cell / scale,
                        (x1 + 1) * cell / scale, (y1 + 1) * cell / scale))
    out.sort(key=lambda r: (r[2] - r[0]) * (r[3] - r[1]), reverse=True)
    out = out[: _SOM_CONTOUR_LIMIT * 2]
    out.sort(key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
    return out


def _som_contour_boxes(img, sw: int, sh: int, scale: float,
                       existing: list[dict]) -> list[dict]:
    """Contour candidates that are not already one of the tree's boxes."""
    try:
        found = (_som_contour_cv2(img, sw, sh, scale) if _HAS_CV2
                 else _som_contour_pil(img, sw, sh, scale))
    except Exception as e:
        print(f"[ComputerControl] cv2 contours failed ({e}); using edges")
        try:
            found = _som_contour_pil(img, sw, sh, scale)
        except Exception as inner:
            print(f"[ComputerControl] edge boxes failed: {inner}")
            return []

    kept: list[dict] = []
    for rect in found:
        # The tree's rectangle for the same control is exact; the contour is an
        # approximation of it, so the approximation is dropped.
        if any(_som_overlap(rect, e["rect"]) >= 0.4 for e in existing):
            continue
        if any(_som_overlap(rect, k["rect"]) >= 0.6 for k in kept):
            continue
        kept.append({"rect": rect, "label": "drawn control", "role": "",
                     "why": "edge"})
        if len(kept) >= _SOM_CONTOUR_LIMIT:
            break
    return kept


def _som_annotate(img, boxes: list[dict], scale: float):
    """The screenshot with a numbered badge and a thin box on every candidate."""
    from PIL import Image, ImageDraw, ImageFont

    canvas = img.convert("RGB").copy()
    draw = ImageDraw.Draw(canvas)
    iw, ih = canvas.size
    badge = max(14, min(26, int(iw / 80.0)))
    try:
        font = ImageFont.load_default(size=max(10, int(badge * 0.62)))
    except Exception:
        font = ImageFont.load_default()
    colors = [(255, 40, 40), (30, 200, 90), (40, 120, 255),
              (255, 170, 0), (200, 60, 220), (0, 200, 200)]

    for number, box in enumerate(boxes, 1):
        left, top, right, bottom = box["rect"]
        x0 = max(0, min(iw - 2, int(round(left * scale))))
        y0 = max(0, min(ih - 2, int(round(top * scale))))
        x1 = max(x0 + 1, min(iw - 1, int(round(right * scale))))
        y1 = max(y0 + 1, min(ih - 1, int(round(bottom * scale))))
        colour = colors[(number - 1) % len(colors)]
        draw.rectangle([x0, y0, x1, y1], outline=colour, width=2)

        label = str(number)
        # Tag above the box when there is room, so the badge never covers the
        # very text it is labelling; below it, or inside the corner, when the
        # box is against the top edge.
        bx = min(max(0, x0), max(0, iw - badge - 1))
        by = y0 - badge - 2
        if by < 0:
            by = y1 + 2
            if by + badge >= ih:
                by = y0 + 1
        by = min(max(0, by), max(0, ih - badge - 1))
        draw.rectangle([bx, by, bx + badge, by + badge], fill=colour)
        tb = draw.textbbox((0, 0), label, font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        draw.text((bx + (badge - tw) / 2.0 - tb[0],
                   by + (badge - th) / 2.0 - tb[1]),
                  label, font=font, fill=(255, 255, 255))

    return canvas


def _som_legend(boxes: list[dict], limit: int = 60) -> str:
    """The numbered tags the accessibility tree can actually name.

    A tag gives the model a position; the legend gives it the operating
    system's own word for the same tag. Together they remove the two failure
    modes of each alone: a picture with no text cannot tell "Play" from a
    "Playlist" heading, and a list of names with no picture cannot tell which
    of four buttons called "Close" is the one on screen. Only the tree's own
    boxes are listed — a contour has no name to give, and inventing one would be
    worse than saying nothing.
    """
    lines: list[str] = []
    for number, box in enumerate(boxes, 1):
        if box.get("why") != "uia":
            continue
        name = " ".join(str(box.get("label") or "").split())
        if not name:
            continue
        role = " ".join(str(box.get("role") or "").split()).title() or "Control"
        lines.append(f"[{number}] {role} \"{name[:60]}\"")
        if len(lines) >= limit:
            break
    return "\n".join(lines)


def _screen_find_som(description: str) -> tuple[int, int] | None:
    """Find an element among numbered candidates on the screen.

    THE MIDDLE OF THE THREE FINDERS, and the one that exists for the surfaces
    the other two handle badly: a web page full of identical-looking links, an
    icon-only toolbar, a canvas application whose controls have no names. UIA
    cannot name them, and asking a model for raw coordinates on a whole
    screenshot is the least accurate thing it does.

    So the candidates are enumerated here, where they are exact: every
    interactable element the tree exposes, plus the button-shaped regions edge
    detection finds. Each is outlined and numbered, the model answers with a
    number, and the number indexes back into a rectangle recorded BEFORE the
    picture was drawn. The returned point is that rectangle's centre in mouse
    coordinates — the model never does arithmetic on a coordinate.
    """
    description = (description or "").strip()
    if not description or not _get_api_key():
        return None

    try:
        _require_pyautogui()
        sw, sh = pyautogui.size()
        img = pyautogui.screenshot()
        iw, ih = img.size
        if iw <= 0 or ih <= 0:
            return None
        scale = iw / float(sw)          # physical pixels per logical pixel

        from core import screenview
        try:
            view = screenview.look(allow_ocr=False)
        except Exception as e:
            print(f"[ComputerControl] SoM: accessibility unavailable: {e}")
            view = None

        boxes = _som_uia_boxes(view, sw, sh) if view is not None else []
        boxes += _som_contour_boxes(img, sw, sh, scale, boxes)
        if not boxes:
            print("[ComputerControl] SoM: nothing to tag on this screen")
            return None

        prompt = (
            "This screenshot has numbered candidates marked on it. Each "
            "candidate is outlined with a thin coloured rectangle, and its "
            "number sits in a small filled square at that rectangle's top-left "
            "corner — just above the rectangle when there is no room inside it. "
            f"Which numbered tag marks the UI element described as: "
            f"'{description}'? Reply with ONLY the tag number, or NONE."
        )
        legend = _som_legend(boxes)
        if legend:
            # The names are the accessibility tree's, so they are exact — but
            # they are listed as a lookup, not as the answer: the model still has
            # to see the tag in the picture. Both together is what stops a blind
            # coordinate guess and a same-name mix-up.
            prompt += (
                "\n\nThese tags are named by the operating system's "
                "accessibility tree; use the name when it matches the request "
                "and the position when it does not. Tags not listed have no "
                "accessible name — judge those from the picture alone.\n"
                + legend
            )
        answer = _vision_text(_png_bytes(_som_annotate(img, boxes, scale)),
                              prompt)
        if not answer:
            return None

        numbers = re.findall(r"\d+", answer)
        if not numbers:
            print(f"[ComputerControl] SoM: no tag in {answer[:60]!r}")
            return None

        for token in numbers:
            index = int(token)
            if not 1 <= index <= len(boxes):
                continue
            left, top, right, bottom = boxes[index - 1]["rect"]
            x = int(round((left + right) / 2.0))
            y = int(round((top + bottom) / 2.0))
            x, y = max(0, min(sw - 1, x)), max(0, min(sh - 1, y))
            print(f"[ComputerControl] SoM tag {index} "
                  f"({boxes[index - 1]['why']}) "
                  f"{boxes[index - 1]['label'][:50]!r} -> ({x}, {y})")
            return x, y

        print(f"[ComputerControl] SoM: tag {numbers[0]} is out of "
              f"range 1-{len(boxes)}")
        return None

    except Exception as e:
        print(f"[ComputerControl] SoM find failed: {e}")
        return None


def _screen_find_vision(description: str) -> tuple[int, int] | None:
    """Where is this element? A vision model reads a screenshot and answers.

    The SECOND half of the hybrid finder. It is the only thing that can find
    an element the accessibility tree cannot describe - a game, a canvas, a
    remote desktop, a video - but it costs an API request and its answer is a
    guess from a picture, so it is never asked first.

    Two stages, coarse then fine. The first box is found on the whole display;
    when the target is small the same question is asked again on a 300×300 crop
    of the ORIGINAL screenshot taken around that box, at native resolution. A
    small icon that is twenty pixels wide in the full frame is most of the crop,
    which is the difference between "somewhere near the toolbar" and the exact
    pixel. Coordinates always come back through the full-resolution image into
    the logical space pyautogui clicks in.

    Both images go out with the 0–1000 ruler drawn on them (see _grid_overlay):
    a labelled grid is read off, not estimated.
    """
    api_key = _get_api_key()
    if not api_key:
        print("[ComputerControl] No API key for screen_find")
        return None

    try:
        _require_pyautogui()
        sw, sh = pyautogui.size()          # logical pixels, what a click uses
        img = pyautogui.screenshot()       # physical pixels on a scaled display
        iw, ih = img.size
        if iw <= 0 or ih <= 0:
            return None
        image_bytes = _png_bytes(_grid_overlay(img))

        prompt = (
            f"Locate the UI element described as: '{description}'. "
            "The image has a thin red ruler drawn on it: lines every 100 units "
            "and numbers along the top and left edges, all on the same 0 to "
            "1000 scale where (0,0) is the top-left corner of the image and "
            "(1000,1000) is the bottom-right. Read the box edges off those "
            "lines. Return its bounding box as four integers in the format "
            "[ymin, xmin, ymax, xmax]. Enclose the whole clickable target, not "
            "just the text on it. Reply with ONLY the four numbers, or "
            "NOT_FOUND."
        )

        box = _vision_box(image_bytes, prompt)
        if box is None:
            print(f"[ComputerControl] vision did not find '{description}'")
            return None

        ymin, xmin, ymax, xmax = box
        # Box in physical screenshot pixels.
        px0, px1 = xmin / 1000.0 * iw, xmax / 1000.0 * iw
        py0, py1 = ymin / 1000.0 * ih, ymax / 1000.0 * ih

        # ── Stage 2: coarse-to-fine, only for a small target ─────────────────
        if ((px1 - px0) < _SMALL_TARGET_FRAC * iw
                or (py1 - py0) < _SMALL_TARGET_FRAC * ih):
            cx, cy = (px0 + px1) / 2.0, (py0 + py1) / 2.0
            left   = max(0, int(round(cx)) - _REFINE_HALF)
            top    = max(0, int(round(cy)) - _REFINE_HALF)
            right  = min(iw, left + 2 * _REFINE_HALF)
            bottom = min(ih, top + 2 * _REFINE_HALF)
            # Keep the window a full 300×300 where the screen edge allows it,
            # so the crop is always as sharp as it can be.
            left, right = max(0, right - 2 * _REFINE_HALF), right
            top, bottom = max(0, bottom - 2 * _REFINE_HALF), bottom

            if right - left >= 80 and bottom - top >= 80:
                crop = img.crop((left, top, right, bottom))
                cw, ch = crop.size
                cprompt = (
                    "This image is a magnified crop of a computer screen, with "
                    "a thin red ruler drawn on it: lines every 100 units and "
                    "numbers along the top and left edges on a 0 to 1000 scale "
                    "for THIS crop. Read the box edges off those lines. "
                    f"Locate the UI element described as: '{description}'. "
                    "Return its bounding box as four integers in the format "
                    "[ymin, xmin, ymax, xmax] on that 0 to 1000 scale, "
                    "enclosing the whole clickable target. Reply with ONLY the "
                    "four numbers, or NOT_FOUND."
                )
                cbox = _vision_box(_png_bytes(_grid_overlay(crop)), cprompt)
                if cbox is not None:
                    cymin, cxmin, cymax, cxmax = cbox
                    px0 = left + cxmin / 1000.0 * cw
                    px1 = left + cxmax / 1000.0 * cw
                    py0 = top  + cymin / 1000.0 * ch
                    py1 = top  + cymax / 1000.0 * ch
                    print(f"[ComputerControl] refined '{description}' in "
                          f"{cw}×{ch} crop at ({left}, {top})")

        # Centre of the (possibly refined) box, mapped to logical pixels.
        x = int(round(((px0 + px1) / 2.0) * sw / iw))
        y = int(round(((py0 + py1) / 2.0) * sh / ih))
        x = max(0, min(sw - 1, x))
        y = max(0, min(sh - 1, y))
        print(f"[ComputerControl] Found '{description}' at ({x}, {y}) "
              f"[box {ymin:.0f},{xmin:.0f},{ymax:.0f},{xmax:.0f}]")
        return x, y

    except Exception as e:
        print(f"[ComputerControl] screen_find failed: {e}")

    return None


def _screen_find_element(description: str) -> tuple[int, int] | None:
    """Exact centre of a control, from the platform's accessibility tree.

    THE FIRST HALF OF THE HYBRID FINDER, AND WHY IT GOES FIRST
        The operating system already knows where every button, icon, link and
        menu item is - it is the same tree a screen reader uses. It answers
        with an exact rectangle, in the same logical pixels the mouse is
        driven in, costs no API request and cannot hallucinate a position.
        core/screenview.py does the reading and converts the DPI scale, so the
        point returned here is ready to click.

        Only when the tree has nothing to say (a game, a canvas application, a
        remote desktop, a page that exposes no accessibility information) does
        the caller fall back to the vision model in _screen_find_vision.
    """
    description = (description or "").strip()
    if not description:
        return None

    try:
        from core import screenview

        view = screenview.look()
        if not view.elements:
            return None

        # Visual icon/thumbnail/logo/symbol queries must not be hijacked by a
        # loose UIA text match on a shared word (e.g. "purge"). Require a
        # near-exact name match, otherwise fall through to Set-of-Mark.
        _desc_l = description.lower()
        if any(w in _desc_l for w in ("icon", "thumbnail", "logo", "symbol")):
            from difflib import SequenceMatcher
            _best = 0.0
            for _el in (view.elements or []):
                _name = getattr(_el, "label", None) or getattr(_el, "name", "") or ""
                _sim = SequenceMatcher(None, _desc_l, str(_name).lower()).ratio()
                if _sim > _best:
                    _best = _sim
            if _best < 0.85:
                return None

        def clickable(el) -> bool:
            """A real control with a real place to click."""
            try:
                return el.width >= 2 and el.height >= 2
            except Exception:
                return False

        # A Button or MenuItem is the tree saying "this is a thing you press",
        # and its rectangle is where the press has to land. Those come first,
        # before anything merely interactable: a list row or a cell can be
        # clickable too, but its centre is often empty space beside the control
        # the user meant. Containers are never candidates at any stage — their
        # centre is the middle of the display, and clicking there hits whatever
        # happens to be underneath.
        hits = [el for el in view.find(description, limit=12)
                if el.role in (screenview.ROLE_BUTTON, screenview.ROLE_MENUITEM)
                and clickable(el)]
        if not hits:
            hits = [el for el in view.find(description, interactable_only=True,
                                           limit=8) if clickable(el)]
        if not hits:
            # A heading, a label or an icon may be all the tree carries; its
            # rectangle is still a real place on screen.
            hits = [el for el in view.find(description, limit=8)
                    if clickable(el)
                    and el.role not in (screenview.ROLE_WINDOW,
                                        screenview.ROLE_GROUP)]
        if not hits:
            return None

        element = hits[0]
        x, y = element.center
        print(f"[ComputerControl] a11y found '{description}' -> "
              f"{element.role} {element.label[:60]!r} at ({x}, {y})")
        return int(x), int(y)

    except Exception as e:
        print(f"[ComputerControl] accessibility find failed: {e}")
        return None


def _screen_find(description: str) -> tuple[int, int] | None:
    """Find an element on screen: accessibility, then tags, then vision.

    One entry point for every caller, so the cheap, exact answer is always
    tried before the expensive, guessed one. The returned point is in the
    logical space pyautogui clicks in on every path.
    """
    description = (description or "").strip()
    if not description:
        return None

    coords = _screen_find_element(description)
    if coords:
        return coords

    # Named-tree matching failed, but the target may still be IN the tree under
    # a different name, or drawn on a page as a control with no name at all.
    # Tagging every candidate and asking which number it is keeps the exact
    # rectangle while removing the coordinate guess.
    coords = _screen_find_som(description)
    if coords:
        return coords

    print(f"[ComputerControl] no tag for '{description}', using the ruler")
    return _screen_find_vision(description)


# ── Exact screen state ───────────────────────────────────────────────────────
# What a model needs before a multi-step task is not another picture: it is the
# names, roles and centres of the controls that are actually there. The
# accessibility tree has all of it, exactly, for free. This turns one reading
# into a short map the model can reason over and click from.
_STATE_MAX_CONTROLS = 25


def _short(text, limit: int = 60) -> str:
    return " ".join(str(text or "").split())[:limit]


def _address_value(view) -> str:
    """The URL in the browser's address bar, from the tree, or ""."""
    try:
        for el in view.elements:
            label = appidentity.fold(el.label)
            if not any(word in label for word in ("address", "url", "location")):
                continue
            value = str(getattr(el, "value", "") or "").strip()
            if value and value != el.name and not getattr(el, "protected", False):
                return _short(value, 160)
    except Exception:
        pass
    return ""


def _screen_state() -> str:
    """A textual map of the screen: window, browser page, controls and points.

    Never raises. Everything here is measured — the title from the OS, the tabs
    and controls from the accessibility tree, the coordinates from each
    control's own rectangle — so a model given this can click an exact point
    instead of describing where it thinks something is.
    """
    try:
        from core import screenview
    except Exception as e:                                  # noqa: BLE001
        return f"Screen state unavailable: {e}"

    try:
        # Chromium exposes nothing until asked; asking first means the very
        # first map already contains the tabs, the address bar and the page.
        try:
            screenview.wake_chromium(screenview.foreground_handle())
        except Exception:
            pass
        view = screenview.look(budget_s=1.5, allow_ocr=False)
    except Exception as e:                                  # noqa: BLE001
        return f"Screen state unavailable: {e}"

    try:
        sw, sh = pyautogui.size()
    except Exception:
        sw, sh = 1920, 1080

    try:
        lines = [f'active window: "{_short(view.title, 90) or "unknown"}" '
                 f'({view.app or "unknown process"})']

        if _is_browser_app(view.app):
            tabs = [el for el in view.elements
                    if el.role == screenview.ROLE_TAB
                    and el.width > 2 and el.height > 2]
            if tabs:
                lines.append("browser tabs: " + " | ".join(
                    f'{n} "{_short(el.label, 40)}"'
                    for n, el in enumerate(tabs, 1)))
            url = _address_value(view)
            if url:
                lines.append(f"page url: {url}")

        candidates = []
        for el in view.elements:
            try:
                if not el.interactable:
                    continue
                width, height = el.width, el.height
                if width < 2 or height < 2:
                    continue
                if (el.left >= sw or el.top >= sh
                        or el.left + width <= 0 or el.top + height <= 0):
                    continue
                if width * height > 0.6 * sw * sh:
                    continue
                candidates.append(el)
            except Exception:
                continue

        # Largest first: a page's main controls are the big targets, and the
        # tiny ones are mostly icon furniture. Nested duplicates are dropped —
        # the inner label of a button is the same target, not a second one.
        kept = []
        for el in sorted(candidates, key=lambda e: e.area, reverse=True):
            rect = (el.left, el.top, el.left + el.width, el.top + el.height)
            if any(_som_overlap(rect, (k.left, k.top, k.left + k.width,
                                       k.top + k.height)) >= 0.85
                   for k in kept):
                continue
            kept.append(el)
            if len(kept) >= _STATE_MAX_CONTROLS:
                break

        if kept:
            lines.append(f"controls: {len(kept)} of {len(candidates)} "
                         f"interactive, largest first")
            for el in kept:
                x, y = el.center
                lines.append(f'  {el.role} "{_short(el.label, 48) or "(no name)"}" '
                             f'at ({int(x)}, {int(y)}) '
                             f'{int(el.width)}x{int(el.height)}')
        else:
            lines.append("controls: none exposed by the accessibility tree")

        if view.degraded and view.reason:
            lines.append(f"accessibility: {_short(view.reason, 140)}")
        lines.append("click a listed control with action='click' and its (x, y), "
                     "or action='screen_click' with its name")
        return "\n".join(lines)

    except Exception as e:                                  # noqa: BLE001
        return f"Screen state unavailable: {e}"


# ── Act, then verify ─────────────────────────────────────────────────────────
# A click is a promise the screen has to keep. These helpers photograph a small
# area before and after the action and compare them, so the tool's own answer
# says whether anything happened — instead of the model assuming it did and
# reporting success for a click that landed on a covered or disabled control.
_VERIFY_PATCH = 120        # the square watched, in logical pixels
_VERIFY_WAIT = 0.35        # enough for a menu, a tab or a navigation to appear
_VERIFY_PATCH_TOL = 4.0    # mean grey difference that counts as a change
_VERIFY_FRAME_TOL = 2.0    # the same over the whole frame, where change is small


def _capture_patch(x, y):
    """(16×16 grey thumbnail of a 120×120 square at x,y, foreground title)."""
    try:
        _require_pyautogui()
        img = pyautogui.screenshot()
        iw, ih = img.size
        sw, sh = pyautogui.size()
        sx = (iw / float(sw)) if sw else 1.0
        sy = (ih / float(sh)) if sh else 1.0
        px, py = int(round(x * sx)), int(round(y * sy))
        half_x = max(1, int(round(_VERIFY_PATCH / 2.0 * sx)))
        half_y = max(1, int(round(_VERIFY_PATCH / 2.0 * sy)))
        box = (max(0, px - half_x), max(0, py - half_y),
               min(iw, px + half_x), min(ih, py + half_y))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return None
        from PIL import Image
        crop = img.crop(box).convert("L").resize((16, 16), Image.BILINEAR)
        return crop.tobytes(), _active_title()
    except Exception as e:
        print(f"[ComputerControl] verify: patch capture failed: {e}")
        return None


def _capture_frame():
    """(48×48 grey thumbnail of the whole screen, foreground title)."""
    try:
        _require_pyautogui()
        img = pyautogui.screenshot()
        from PIL import Image
        small = img.convert("L").resize((48, 48), Image.BILINEAR)
        return small.tobytes(), _active_title()
    except Exception as e:
        print(f"[ComputerControl] verify: frame capture failed: {e}")
        return None


def _responded(before, after, tol: float) -> bool | None:
    """Did the screen change between two captures? None when unmeasurable."""
    if not before or not after:
        return None
    (b_pixels, b_title), (a_pixels, a_title) = before, after
    if b_title != a_title:
        return True                       # a new window or a new page
    if len(b_pixels) != len(a_pixels):
        return True
    if not b_pixels:
        return None
    mean = sum(abs(a - b) for a, b in zip(a_pixels, b_pixels)) / float(
        len(b_pixels))
    return mean >= tol


def _verdict(responded: bool | None) -> str:
    if responded is None:
        return " (could not verify: no screenshot available)"
    if responded:
        return " — screen updated"
    return (" — no visual change detected — target may be covered or require "
            "a different control")


def _click_description(description: str, *, button: str = "left",
                       clicks: int = 1) -> str:
    """Find an element by description and click it.

    Shared by screen_click and by click / double_click / right_click when the
    user names an element instead of giving coordinates, so all four behave
    identically and only the button and click count differ.
    """
    description = (description or "").strip()
    if not description:
        return "No element description was given."

    coords = _screen_find(description)
    if not coords:
        return f"Element not found on screen: '{description}'"

    time.sleep(0.2)
    # Travel to the point before clicking so the aim is visible: a wrong guess
    # reads as the cursor stopping somewhere unexpected, which the user can
    # interrupt, instead of a click arriving out of nowhere.
    _move(coords[0], coords[1], duration=0.15)
    time.sleep(0.05)

    # Captured AFTER the pointer has arrived, so the hover highlight the move
    # itself caused is part of the "before" picture and cannot be mistaken for
    # the click having worked.
    before = _capture_patch(coords[0], coords[1])
    _click(x=coords[0], y=coords[1], button=button, clicks=clicks)
    time.sleep(_VERIFY_WAIT)
    after = _capture_patch(coords[0], coords[1])
    responded = _responded(before, after, _VERIFY_PATCH_TOL)

    verb = ("Double-clicked" if clicks >= 2
            else "Right-clicked" if button == "right"
            else "Clicked")
    print(f"[ComputerControl] {verb} '{description}' at {coords} "
          f"responded={responded}")
    return f"{verb} '{description}' at {coords}{_verdict(responded)}."


# ── Browser work ─────────────────────────────────────────────────────────────
# A browser is the one surface where clicking is least reliable and keyboard
# navigation is most reliable. The page reflows, links shift by a pixel, and an
# advert loads under the cursor between the screenshot and the click. The
# browser's own find box names the target in text, which does not move, and the
# tab strip is a list of named rectangles in the accessibility tree once
# Chromium has been woken.
_BROWSER_PROCS = (
    "chrome", "chromium", "msedge", "brave", "firefox", "opera", "vivaldi",
    "librewolf", "waterfox", "arc",
)
_TAB_CYCLE_LIMIT = 12

# Words that name a player control rather than a passage of text. Ctrl+F on
# "Play" lands on the "Playlist" heading before the button, and Enter then opens
# a page instead of starting the song. These go straight to the visual finder,
# which looks at the control itself.
_MEDIA_WORDS = frozenset({
    "play", "pause", "next", "previous", "prev", "shuffle", "repeat",
    "like", "unlike", "subscribe", "mute", "unmute", "dislike",
})

# Words that only say WHICH control is meant, never what it does. Dropped
# before the check below so "the Play button" is still a player control.
_MEDIA_NOISE = frozenset({
    "the", "a", "an", "button", "icon", "control", "track", "song",
    "music", "video", "page", "player",
})


def _is_media_control(description: str) -> bool:
    """Is this description naming a player control rather than page text?

    "Play" is the case this exists for: Ctrl+F stops at the "Playlist" heading
    before the button, and Enter then follows the wrong match. A description
    with any other real word in it ("play playlist") stays on the find route,
    because then the text is probably what the user meant.
    """
    words = [w for w in re.split(r"[^a-z0-9]+",
                                 str(description or "").lower())
             if w and w not in _MEDIA_NOISE]
    return bool(words) and all(w in _MEDIA_WORDS for w in words)


def _settle_browser(pause: float = 0.25) -> None:
    """Let a just-switched tab settle, then wake its accessibility tree.

    Switching tabs replaces the page, and Chromium rebuilds the new page's
    subtree in the background. Read it immediately and you get the previous
    tab's controls; the pause plus the wake-up message are what make the next
    read or click see the tab that is now in front.
    """
    time.sleep(pause)
    try:
        from core import screenview
        screenview.wake_chromium(screenview.foreground_handle())
    except Exception as e:
        print(f"[ComputerControl] browser settle failed: {e}")


def _is_browser_app(app: str) -> bool:
    """Is this process a browser we can drive by keyboard?

    Matched against the PROCESS name, never the window title: "knowledge base"
    contains "edge", and a false positive here would send Ctrl+F into a text
    editor and type the search over the user's work.
    """
    folded = appidentity.fold(str(app or ""))
    if not folded:
        return False
    stub = folded[:-4] if folded.endswith(".exe") else folded
    return any(stub.startswith(name) for name in _BROWSER_PROCS)


def _focus_browser():
    """Bring a browser forward. Returns (found, title, view-or-None).

    The foreground window is checked first, so the normal case — the user is
    looking at the page they just asked about — neither scans the accessibility
    tree again nor steals focus from the window they chose.
    """
    try:
        from core import screenview

        view = screenview.look(budget_s=0.6, allow_ocr=False)
        if _is_browser_app(view.app):
            return True, str(view.title or ""), view
        for entry in view.windows or ():
            try:
                app, title = entry
            except (TypeError, ValueError):
                continue
            if _is_browser_app(app) and title:
                _focus_window(str(title))
                time.sleep(0.25)
                return True, str(title), None
    except Exception as e:
        print(f"[ComputerControl] browser focus failed: {e}")
    return False, "", None


def _active_title() -> str:
    """The foreground window's title, read cheaply where possible."""
    try:
        import pygetwindow as gw
        window = gw.getActiveWindow()
        title = str(getattr(window, "title", "") or "")
        if title:
            return title
    except Exception:
        pass
    try:
        from core import screenview
        return str(screenview.look(budget_s=0.4, allow_ocr=False).title or "")
    except Exception:
        return ""


def _web_click(description: str, new_tab: bool = False) -> str:
    """Activate a link or button by its visible text, through the find box.

    Ctrl+F, the exact text, Esc, Enter. The find box matches the page's own DOM
    text, so the target is found the way the browser itself finds it — no
    coordinates, nothing to miss when the page moves. If the find box does not
    end up holding the text, the keystrokes went to the wrong window and the
    visual finder takes over instead of pressing Enter into whatever is focused.
    """
    description = (description or "").strip()
    if not description:
        return ("web_click needs the visible text of the link or button in "
                "'description'.")

    found, window, _view = _focus_browser()
    if not found:
        print("[ComputerControl] web_click: no browser in front, clicking visually")
        return _click_description(description)

    # A player control is one word with a dozen near-matches around it. The
    # find box would stop at the first "Playlist" and Enter would follow it, so
    # those skip straight to the element that is actually drawn as a control.
    if _is_media_control(description):
        print(f"[ComputerControl] web_click: '{description}' is a media "
              f"control, clicking it visually")
        return _click_description(description)

    _hotkey("ctrl", "f")
    time.sleep(0.15)
    _smart_type(description, clear_first=True)
    time.sleep(0.15)

    typed = None
    try:
        from core import screenview
        typed = screenview.focused_field_value()
    except Exception:
        typed = None

    if typed is not None and appidentity.fold(typed) != appidentity.fold(description):
        _press("esc")
        print(f"[ComputerControl] web_click: find box held {typed!r}, "
              f"clicking visually")
        return _click_description(description)

    _press("esc")
    time.sleep(0.08)
    # Where to watch for the response: a new tab appears in the tab strip, a
    # navigation changes the page under it. For a new tab the strip is watched
    # directly, because it is the only thing that moves.
    watch = None
    if new_tab:
        try:
            sw, _sh = pyautogui.size()
        except Exception:
            sw = 1920
        watch = (max(60, sw // 3), 24)
    before = _capture_patch(*watch) if watch else _capture_frame()
    if new_tab:
        _hotkey("ctrl", "enter")
    else:
        _press("enter")
    time.sleep(_VERIFY_WAIT)
    after = _capture_patch(*watch) if watch else _capture_frame()
    responded = _responded(before, after,
                           _VERIFY_PATCH_TOL if watch else _VERIFY_FRAME_TOL)

    combo = "Ctrl+Enter" if new_tab else "Enter"
    print(f"[ComputerControl] web_click: '{description}' -> {combo} "
          f"in {window!r} responded={responded}")
    return (f"Searched '{description}' in {window or 'the browser'} and pressed "
            f"{combo}{_verdict(responded)}.")


def _switch_tab(tab_name: str = "", tab_index=None) -> str:
    """Switch browser tabs by number, by name, or by cycling until it matches.

    Three routes in order of how much they assume:
      tab_index     Ctrl+1 … Ctrl+8, the browser's own numbered shortcut.
      tab_name      the tab's rectangle from the accessibility tree, clicked.
      tab_name      otherwise Ctrl+Tab until the window title contains the name.
    """
    name = str(tab_name or "").strip()
    index = None
    if tab_index is not None:
        try:
            index = int(tab_index)
        except (TypeError, ValueError):
            index = None
    if index is None and name.isdigit():
        index, name = int(name), ""

    found, window, view = _focus_browser()
    if not found:
        return ("No browser window could be found to switch tabs in. Open the "
                "browser first, then ask again.")

    if index is not None:
        if not 1 <= index <= 8:
            return (f"tab_index has to be 1 to 8 (Ctrl+1 to Ctrl+8); {index} is "
                    "outside that range.")
        _hotkey("ctrl", str(index))
        _settle_browser()
        return f"Switched to tab {index} in {window or 'the browser'}."

    if not name:
        return ("switch_tab needs 'tab_name' (the visible tab title) or "
                "'tab_index' (1-8).")

    from core import screenview

    if view is None:
        # The browser was found behind another window; the reading that proved
        # it was not the browser's own tree, so read it now that it is in front.
        try:
            view = screenview.look(allow_ocr=False)
        except Exception:
            view = None

    want = appidentity.fold(name)
    tab = None
    for element in (view.elements if view is not None else ()):
        try:
            if element.role != screenview.ROLE_TAB:
                continue
            if element.width < 2 or element.height < 2:
                continue
            label = appidentity.fold(element.label)
        except Exception:
            continue
        if not label:
            continue
        if want == label or want in label or (len(label) >= 3 and label in want):
            tab = element
            break

    if tab is not None:
        x, y = tab.center
        _click(int(x), int(y))
        _settle_browser()
        print(f"[ComputerControl] switch_tab: clicked {tab.label[:40]!r}")
        return f"Switched to the '{tab.label or name}' tab."

    # No tab carried that name in the tree — cycle the browser and read the
    # window title after each step, which is the tab's own title.
    start = _active_title()
    visited = [start]
    for _ in range(_TAB_CYCLE_LIMIT):
        _hotkey("ctrl", "tab")
        time.sleep(0.22)
        title = _active_title()
        if want and want in appidentity.fold(title):
            _settle_browser()
            print(f"[ComputerControl] switch_tab: cycled to {title!r}")
            return f"Switched to the '{name}' tab."
        if title == start and len(visited) > 2:
            break
        visited.append(title)

    seen = []
    for title in visited:
        short = (title or "").split(" - ")[0].strip()
        if short and short not in seen:
            seen.append(short)
    listing = "; ".join(seen[:10]) or "none could be read"
    return (f"No tab matching '{name}' was found after checking every open tab. "
            f"Tabs seen: {listing}.")


def computer_control(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    Dispatch table for all computer control actions.

    parameters keys (all optional unless noted):
      action        : (required) one of the actions listed below
      text          : text to type or paste
      x, y          : screen coordinates
      keys          : hotkey string, e.g. 'ctrl+c'
      key           : single key name, e.g. 'enter'; media keys
                      'play/pause', 'next', 'prev', 'volume_up',
                      'volume_down', 'volume_mute' are sent globally
      direction     : 'up' | 'down' | 'left' | 'right'
      amount        : scroll amount (default: 3)
      seconds       : wait duration
      title         : window title fragment for focus_window
      description   : natural-language element description for screen_find,
                      screen_click, click, double_click and right_click; the
                      visible text of the link/button for web_click
      button        : 'left' | 'right' | 'middle' (default: left)
      clicks        : click count for click/screen_click (default: 1)
      type          : data type for random_data
      field         : memory field name for user_data
      clear_first   : bool, clear field before typing (default: true)
      path          : save path for screenshot (must be inside home dir)
      tab_name      : visible tab title for switch_tab
      tab_index     : 1-based tab number for switch_tab (Ctrl+1 … Ctrl+8)
      new_tab       : bool, open the web_click result in a new tab

    Actions:
      type          — type text at cursor
      smart_type    — clear field + type (clipboard-backed)
      click         — left click (x,y, or 'description' to find the element)
      double_click  — double left click (x,y, or 'description')
      right_click   — right click (x,y, or 'description')
      move          — move mouse
      drag          — click-drag between two points
      hotkey        — key combination
      press         — single key, including global media/volume keys
      scroll        — scroll the wheel
      copy          — read clipboard
      paste         — write + paste clipboard
      screenshot    — capture screen (safe path only)
      wait          — sleep N seconds
      clear_field   — select-all + delete
      focus_window  — bring window to foreground
      screen_find   — find an element (a11y, then Set-of-Mark, then vision)
      get_screen_state — exact map: window, browser url/tabs, top controls
      screen_click  — find an element and click it (left/right/double)
      web_click     — activate a named link/button in the browser
      switch_tab    — switch browser tabs by name or number
      random_data   — generate fake form data
      user_data     — pull real data from memory
    """
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    if not action:
        return "No action specified for computer_control."

    if player:
        # Terminal, not the HUD: the activity log is for the conversation and
        # for problems, not a receipt for every keystroke. See
        # core/outcome.is_problem().
        print(f"[ComputerControl] {action}")

    print(f"[ComputerControl] > {action}  {params}")

    try:

        if action == "type":
            return _type(params.get("text", ""))

        if action == "smart_type":
            return _smart_type(
                params.get("text", ""),
                clear_first=params.get("clear_first", True),
            )

        if action in ("click", "left_click", "double_click", "right_click"):
            button = "right" if action == "right_click" else "left"
            clicks = 2 if action == "double_click" else 1
            x, y = params.get("x"), params.get("y")
            desc = (params.get("description") or "").strip()

            # An element named in words is found the same way screen_click
            # finds it. Coordinates still win when both are given, because a
            # caller that measured a point means that point — but a model that
            # fills every integer field with its default 0 has not measured
            # anything, and (0, 0) is pyautogui's corner failsafe anyway.
            try:
                has_point = (x is not None and y is not None
                             and (int(x), int(y)) != (0, 0))
            except (TypeError, ValueError):
                has_point = False
            if not has_point and desc:
                return _click_description(desc, button=button, clicks=clicks)
            return _click(x, y, button, clicks)

        if action == "move":
            return _move(int(params.get("x", 0)), int(params.get("y", 0)))

        if action == "drag":
            return _drag(
                int(params.get("x1", 0)), int(params.get("y1", 0)),
                int(params.get("x2", 0)), int(params.get("y2", 0)),
            )

        if action == "hotkey":
            raw  = params.get("keys", "")
            keys = [k.strip() for k in raw.split("+")] if isinstance(raw, str) else raw
            return _hotkey(*keys)

        if action == "press":
            return _press(params.get("key", "enter"))

        if action == "scroll":
            return _scroll(
                direction=params.get("direction", "down"),
                amount=int(params.get("amount", 3)),
            )

        if action == "copy":
            return _clipboard_get()

        if action == "paste":
            return _clipboard_paste(params.get("text", ""))

        if action == "screenshot":
            return _screenshot(params.get("path"))

        if action == "get_screen_state":
            return _screen_state()

        if action == "screen_find":
            coords = _screen_find(params.get("description", ""))
            return f"{coords[0]},{coords[1]}" if coords else "NOT_FOUND"

        if action == "screen_click":
            desc   = (params.get("description") or "").strip()
            if not desc:
                return ("screen_click needs a 'description' of the element to "
                        "click, or use action='click' with 'x' and 'y'.")
            button = str(params.get("button") or "left").strip().lower()
            if button not in ("left", "right", "middle"):
                button = "left"
            clicks = max(1, min(3, int(params.get("clicks") or 1)))
            return _click_description(desc, button=button, clicks=clicks)

        if action == "web_click":
            return _web_click(
                params.get("description") or params.get("text") or "",
                new_tab=bool(params.get("new_tab", False)),
            )

        if action == "switch_tab":
            return _switch_tab(
                params.get("tab_name") or params.get("text") or "",
                params.get("tab_index"),
            )

        if action == "wait":
            secs = float(params.get("seconds", 1.0))
            secs = min(secs, 30.0)
            time.sleep(secs)
            return f"Waited {secs}s"

        if action == "clear_field":
            return _clear_field()

        if action == "focus_window":
            return _focus_window(params.get("title", ""))

        if action in ("close_app", "close_application", "quit_app"):
            return _close_app(
                params.get("app_name") or params.get("text") or "",
                confirmed_index=params.get("confirmed"),
            )

        if action == "random_data":
            dt     = params.get("type", "name")
            result = _random_data(dt)
            print(f"[ComputerControl] 🎲 random {dt} → {result}")
            return result

        if action == "user_data":
            field   = params.get("field", "name")
            profile = _user_profile()
            value   = profile.get(field, "")
            if not value:
                value = _random_data(field)
                print(f"[ComputerControl] ⚠️ No '{field}' in memory, using random: {value}")
            return value

        return f"Unknown action: '{action}'"

    except Exception as e:
        print(f"[ComputerControl] ❌ {action}: {e}")
        return f"computer_control '{action}' failed: {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "computer_control",
    # "core" keeps this tool on every engine's list even under the tightest
    # tool budget: being able to click the screen is not a bonus capability.
    "tier": "core",
    "description": (
        "Direct computer control: click on any visible UI element, icon, button, "
        "text, or coordinate on the screen; type text; press hotkeys; scroll; "
        "take screenshots; and close applications. "
        "CRITICAL: Whenever the user asks to click, tap, select, or press anything "
        "visible on the screen (e.g., 'click on Chrome', 'click the Save button', "
        "'click at the top right'), ALWAYS call this tool with action='screen_click' "
        "and put a clear visual description of the target in 'description' (or use "
        "action='click' with 'x' and 'y' if exact coordinates are known). "
        "The same 'description' works with action='double_click' and "
        "action='right_click'. Clicking the screen is a capability you have: "
        "never tell the user you cannot do it. "
        "On a web page prefer action='web_click' with the visible text of the "
        "link or button in 'description' (add 'new_tab': true to open it in a "
        "new tab): it finds the text with the browser's own find box and "
        "activates the match, so it cannot miss when the page shifts. Use "
        "action='switch_tab' with 'tab_name' (the tab's visible title) or "
        "'tab_index' (1-8) to move between browser tabs. "
        "For unlabeled icons, video controls and desktop or canvas elements use "
        "action='screen_click': it reads the accessibility tree first and, when "
        "that cannot name the target, numbers every candidate on a Set-of-Mark "
        "image so the tag it picks is an exact recorded rectangle rather than a "
        "guess. "
        "Use action='get_screen_state' when you need an exact map before a "
        "multi-step task or after a click did nothing: it returns the active "
        "window, the browser's tabs and URL, and the (x, y) centre of the "
        "largest visible controls, so you can click a coordinate instead of "
        "guessing. "
        "Every screen_click, click-by-description and web_click verifies itself: "
        "its answer ends with 'screen updated' or 'no visual change detected'. "
        "Take that verdict literally — on no change, do not claim success; read "
        "get_screen_state or try a different control or shortcut. "
        "For music and video playback, volume or skipping tracks use "
        "action='press' with key='play/pause' | 'next' | 'prev' | 'volume_up' | "
        "'volume_down' | 'volume_mute': these are system media keys, delivered "
        "to the media session itself, so they work in any tab and without "
        "focusing the browser. Never run a shell command for playback or volume. "
        "Use action='close_app' with 'app_name' to close a named application. "
        "To OPEN an application use open_app instead."
    ),
    "brief": (
        "Controls mouse and keyboard: action='screen_click' with 'description' "
        "clicks anything visible and reports whether the screen responded, "
        "'get_screen_state' maps the window, browser tabs/URL and control "
        "coordinates, 'web_click' opens a named link/button in the browser, "
        "'switch_tab' moves between tabs, 'type'/'hotkey' drive the keyboard, "
        "'close_app' closes apps."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "type | smart_type | click | double_click | right_click | hotkey | press | scroll | move | copy | paste | screenshot | wait | clear_field | focus_window | close_app | screen_find | get_screen_state | screen_click | web_click | switch_tab | random_data | user_data"
            },
            "app_name": {
                "type": "STRING",
                "description": (
                    "For close_app: the application to close, named as the "
                    "user said it. Any application running on the machine "
                    "works - there is no fixed list. Never leave this empty."
                )
            },
            "confirmed": {
                "type": "BOOLEAN",
                "description": (
                    "For close_app: set true only after the tool asked which "
                    "application was meant AND the user answered. Pass their "
                    "answer in 'app_name'."
                )
            },
            "text": {
                "type": "STRING",
                "description": "Text to type or paste"
            },
            "x": {
                "type": "INTEGER",
                "description": "X coordinate"
            },
            "y": {
                "type": "INTEGER",
                "description": "Y coordinate"
            },
            "button": {
                "type": "STRING",
                "description": "Mouse button for click/screen_click: left | right | middle (default: left)"
            },
            "clicks": {
                "type": "INTEGER",
                "description": "Click count for click/screen_click (default: 1; 2 is a double click)"
            },
            "keys": {
                "type": "STRING",
                "description": "Key combination e.g. 'ctrl+c'"
            },
            "key": {
                "type": "STRING",
                "description": (
                    "Single key e.g. 'enter'. For media and volume use this "
                    "instead of a shell command: 'play/pause', 'next', 'prev', "
                    "'volume_up', 'volume_down', 'volume_mute' — they are sent "
                    "as system media keys, so they work in any tab, even when "
                    "the browser is not focused"
                )
            },
            "direction": {
                "type": "STRING",
                "description": "up | down | left | right"
            },
            "amount": {
                "type": "INTEGER",
                "description": "Scroll amount (default: 3)"
            },
            "seconds": {
                "type": "NUMBER",
                "description": "Seconds to wait"
            },
            "title": {
                "type": "STRING",
                "description": "Window title for focus_window"
            },
            "description": {
                "type": "STRING",
                "description": (
                    "Element description for screen_find/screen_click, for "
                    "click/double_click/right_click when no x,y is given, and "
                    "the visible text of the link or button for web_click"
                )
            },
            "tab_name": {
                "type": "STRING",
                "description": (
                    "For switch_tab: the visible title of the browser tab to "
                    "switch to, as the user said it"
                )
            },
            "tab_index": {
                "type": "INTEGER",
                "description": (
                    "For switch_tab: the tab's position, 1-based (1-8). Use "
                    "this only when the user names a position, e.g. 'the third "
                    "tab'"
                )
            },
            "new_tab": {
                "type": "BOOLEAN",
                "description": (
                    "For web_click: open the link in a new tab instead of the "
                    "current one (default: false)"
                )
            },
            "type": {
                "type": "STRING",
                "description": "Data type for random_data"
            },
            "field": {
                "type": "STRING",
                "description": "Field for user_data: name|email|city"
            },
            "clear_first": {
                "type": "BOOLEAN",
                "description": "Clear field before typing (default: true)"
            },
            "path": {
                "type": "STRING",
                "description": "Save path for screenshot"
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": computer_control,
}
