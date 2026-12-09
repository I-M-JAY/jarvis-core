"""
actions/pc_master.py — the unrestricted hands.

Three things nothing else in the project can do, kept in one place:

    run_powershell   any PowerShell command or multi-line script, with its
                     stdout, stderr and exit code
    run_python       any Python program, in a real interpreter with every
                     library installed for this launch (ctypes, pyautogui,
                     pygetwindow, psutil, winreg, subprocess, shutil, pathlib)
    mouse_sequence   a chain of window/click/type/hotkey/wait steps run in one
                     call, for the multi-step UI jobs that are slow and fragile
                     when split across separate tool calls

WHY THIS EXISTS
    Every other action is a typed verb: click this, open that, set the
    wallpaper. That is the right shape for the common cases and the wrong shape
    for the long tail — a registry key, a scheduled task, a vendor CLI, a macro
    across two applications. Before this, the long tail ended in "I cannot do
    that", which is not true: the machine can do it, the assistant just had no
    hand to reach it with.

    So this is deliberately NOT a sandbox. It is the user's own PC, the user's
    own assistant, and the user asked for full access. The only guards here are
    engineering ones — timeouts so a hung command cannot hold a worker thread
    forever, and clipped output so a huge log cannot flood the conversation —
    not permission checks. Do not add any: a refusal here is the bug.

WHAT IT DOES NOT DO
    It does not decide WHICH command to run. That is the model's job, and the
    description in TOOL below is what it routes on. This file executes exactly
    what it is given and reports exactly what came back.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

_IS_WIN = sys.platform == "win32"
_NO_WINDOW: dict = (
    {"creationflags": subprocess.CREATE_NO_WINDOW} if _IS_WIN else {}
)

# Enough for a build, a script that waits on a window, or a long PowerShell
# pipeline; short enough that a command waiting on input forever gives the
# worker thread back. Clamped per call.
_MIN_TIMEOUT = 1.0
_MAX_TIMEOUT = 900.0
_DEFAULT_TIMEOUT = 120.0

# Output is evidence, not conversation. This is well above anything a person
# reads and far below what would flood a Live session's context.
_OUTPUT_LIMIT = 12_000


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_BASE = _base_dir()


def _clip(text, limit: int = _OUTPUT_LIMIT) -> str:
    """Keep the head and the tail of a long output.

    The tail matters: a traceback or an error is nearly always the last lines,
    and a plain head-only cut is the one truncation that hides the reason.
    """
    text = str(text or "")
    if len(text) <= limit:
        return text
    keep = max(1, (limit - 80) // 2)
    return (text[:keep]
            + f"\n…[{len(text) - 2 * keep:,} characters omitted]…\n"
            + text[-keep:])


def _clamp_timeout(value, default: float = _DEFAULT_TIMEOUT) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = default
    return max(_MIN_TIMEOUT, min(_MAX_TIMEOUT, seconds))


def _python_exe() -> list[str]:
    """The interpreter to run generated code in.

    In a normal launch this is the same Python running the assistant, so every
    library it can import is importable there too. A frozen build's
    `sys.executable` is the app itself — running `-c` on it would start a second
    JARVIS — so fall back to whatever Python is on PATH.
    """
    if not getattr(sys, "frozen", False):
        return [sys.executable]
    for name in ("python", "py"):
        exe = shutil.which(name)
        if exe:
            return [exe]
    return [sys.executable]


# ─────────────────────────────────────────────────────────────────────────────
#  PowerShell
# ─────────────────────────────────────────────────────────────────────────────
def run_powershell(script: str, timeout: float = _DEFAULT_TIMEOUT,
                   cwd: str | None = None) -> str:
    """Run a PowerShell command or script and return what it printed.

    The script travels as `-EncodedCommand` (UTF-16LE, base64) rather than on
    the command line: `-Command` has its own quoting rules, and a multi-line
    script with quotes in it is exactly where those rules break. Encoding also
    keeps non-ASCII text intact.

    Both streams are returned with the exit code. `$ErrorActionPreference` is
    left at Continue, so a non-terminating error is reported rather than
    silently swallowed — the caller decides what it means.
    """
    script = str(script or "").strip()
    if not script:
        return "status=failed action=run_powershell reason=\"no command was given\""

    if not _IS_WIN:
        return ("status=failed action=run_powershell reason=\"PowerShell is only "
                "available on Windows\"")

    timeout = _clamp_timeout(timeout)
    workdir = str(cwd or "").strip() or str(_BASE)
    if not Path(workdir).is_dir():
        workdir = str(_BASE)

    # UTF-8 on both ends, so a Turkish or Japanese path in the output survives.
    # Progress is silenced: PowerShell serialises progress records to stderr as
    # CLIXML, which would otherwise arrive as noise on every first command.
    prepared = (
        "$ProgressPreference='SilentlyContinue';"
        "$ErrorActionPreference='Continue';"
        "$OutputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        + script
    )
    encoded = base64.b64encode(prepared.encode("utf-16-le")).decode("ascii")
    cmd = ["powershell", "-NoProfile", "-NoLogo", "-NonInteractive",
           "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]

    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=workdir,
            **_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as e:
        partial = _clip((e.stdout or "") if isinstance(e.stdout, str)
                        else (e.stdout or b"").decode("utf-8", "replace"), 4000)
        return (f"status=unverified action=run_powershell timeout={timeout:.0f}s"
                + (f"\npartial output:\n{partial}" if partial else "")
                + " -- NOT confirmed. The command was stopped at the timeout, but "
                  "anything it did before then still happened; check before "
                  "retrying. Tell the user you cannot confirm the result.")
    except FileNotFoundError:
        return ("status=failed action=run_powershell reason=\"powershell.exe was "
                "not found on PATH\"")
    except Exception as e:                                  # noqa: BLE001
        return f"status=failed action=run_powershell reason={_clip(str(e), 400)!r}"

    elapsed = time.monotonic() - started
    out = _clip(proc.stdout)
    err = _clip(proc.stderr)
    status = "done" if proc.returncode == 0 else "failed"
    lines = [
        f"status={status} action=run_powershell exit={proc.returncode} "
        f"duration={elapsed:.2f}s",
    ]
    if out:
        lines.append(f"stdout:\n{out}")
    if err:
        lines.append(f"stderr:\n{err}")
    if not out and not err:
        lines.append("(no output)")
    if proc.returncode != 0:
        lines.append("The command ran and returned a non-zero exit code.")
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
#  Python
# ─────────────────────────────────────────────────────────────────────────────
# Bound into the code's namespace before it runs, so a one-line macro can say
# `pyautogui.click(500, 300)` without an import. Anything that is not installed
# is left as None rather than failing the whole program.
_PRELUDE = """\
import os, sys, time, json, re, subprocess, shutil, pathlib, ctypes
try:
    import pyautogui
except Exception:
    pyautogui = None
try:
    import pygetwindow
except Exception:
    pygetwindow = None
try:
    import psutil
except Exception:
    psutil = None
try:
    import winreg
except Exception:
    winreg = None
"""

# Runs in the child. The user's code arrives on stdin so that a `from __future__`
# import at its top still compiles (it would not if it were appended after the
# prelude in one string), and so quoting never has to survive a command line.
#
# __PRELUDE__ is substituted with .replace(), not .format(): this snippet is
# full of braces (dict literals, f-strings) and .format() would eat them.
_RUNNER = """\
import sys
code = sys.stdin.read()
ns = {"__name__": "__main__"}
prelude = __PRELUDE__
exec(compile(prelude, "<pc_master-prelude>", "exec"), ns)
exec(compile(code, "<pc_master>", "exec"), ns)
"""


def run_python(code: str, timeout: float = _DEFAULT_TIMEOUT,
               cwd: str | None = None) -> str:
    """Run a Python program in a real interpreter and return its output.

    A subprocess rather than `exec` in this process, for two reasons: a program
    that loops forever or calls `sys.exit` cannot take the assistant down with
    it, and the timeout can actually kill it. Everything installed for this
    launch is importable there, and the common modules are already bound.
    """
    code = str(code or "")
    if not code.strip():
        return "status=failed action=run_python reason=\"no code was given\""

    timeout = _clamp_timeout(timeout)
    workdir = str(cwd or "").strip() or str(_BASE)
    if not Path(workdir).is_dir():
        workdir = str(_BASE)

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.setdefault("PYTHONUNBUFFERED", "1")

    cmd = _python_exe() + ["-u", "-c", _RUNNER.replace("__PRELUDE__", repr(_PRELUDE))]
    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            input=code,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=workdir,
            env=env,
            **_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as e:
        partial = _clip((e.stdout or "") if isinstance(e.stdout, str)
                        else (e.stdout or b"").decode("utf-8", "replace"), 4000)
        return (f"status=unverified action=run_python timeout={timeout:.0f}s"
                + (f"\npartial output:\n{partial}" if partial else "")
                + " -- NOT confirmed. The program was stopped at the timeout, but "
                  "anything it did before then still happened; check before "
                  "retrying. Tell the user you cannot confirm the result.")
    except FileNotFoundError:
        return ("status=failed action=run_python reason=\"no Python interpreter "
                "was found to run the code\"")
    except Exception as e:                                  # noqa: BLE001
        return f"status=failed action=run_python reason={_clip(str(e), 400)!r}"

    elapsed = time.monotonic() - started
    out = _clip(proc.stdout)
    err = _clip(proc.stderr)
    status = "done" if proc.returncode == 0 else "failed"
    lines = [
        f"status={status} action=run_python exit={proc.returncode} "
        f"duration={elapsed:.2f}s",
    ]
    if out:
        lines.append(f"stdout:\n{out}")
    if err:
        lines.append(f"stderr:\n{err}")
    if not out and not err:
        lines.append("(no output)")
    if proc.returncode != 0:
        lines.append("The program ran and exited non-zero; read stderr above.")
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
#  Chained mouse / keyboard
# ─────────────────────────────────────────────────────────────────────────────
_MAX_STEPS = 60


def _step_text(index: int, step: dict, result: str) -> str:
    action = str(step.get("action") or "?").strip().lower()
    return f"{index}. {action}: {result}"


def _run_step(step: dict) -> str:
    """One step of a mouse_sequence, through computer_control's own helpers.

    Reusing them rather than re-implementing the clicks is what keeps the
    sequence identical to a single call: the same native SendInput path, the
    same window finder, the same element finder. A step this file does not know
    is an error, not something guessed at.
    """
    from actions import computer_control as cc

    action = str(step.get("action") or "").strip().lower()
    if not action:
        raise ValueError("a step has no 'action'")

    if action in ("focus", "focus_window", "activate", "window"):
        title = str(step.get("title") or step.get("text") or "").strip()
        if not title:
            raise ValueError("focus needs a 'title'")
        return cc._focus_window(title)

    if action in ("click", "left_click", "double_click", "right_click"):
        button = "right" if action == "right_click" else str(
            step.get("button") or "left").lower()
        clicks = 2 if action == "double_click" else int(step.get("clicks") or 1)
        desc = str(step.get("description") or "").strip()
        if step.get("x") is not None and step.get("y") is not None:
            return cc._click(int(step["x"]), int(step["y"]), button, clicks)
        if desc:
            return cc._click_description(desc, button=button, clicks=clicks)
        return cc._click(None, None, button, clicks)

    if action in ("screen_click", "click_element"):
        desc = str(step.get("description") or "").strip()
        if not desc:
            raise ValueError("screen_click needs a 'description'")
        button = str(step.get("button") or "left").lower()
        clicks = max(1, min(3, int(step.get("clicks") or 1)))
        return cc._click_description(desc, button=button, clicks=clicks)

    if action in ("move", "move_to"):
        if step.get("x") is None or step.get("y") is None:
            raise ValueError("move needs 'x' and 'y'")
        return cc._move(int(step["x"]), int(step["y"]),
                        float(step.get("duration") or 0.3))

    if action == "drag":
        return cc._drag(
            int(step.get("x1", 0)), int(step.get("y1", 0)),
            int(step.get("x2", 0)), int(step.get("y2", 0)),
            float(step.get("duration") or 0.5),
        )

    if action in ("type", "write", "text"):
        return cc._type(str(step.get("text") or ""))

    if action == "smart_type":
        return cc._smart_type(str(step.get("text") or ""),
                              clear_first=bool(step.get("clear_first", True)))

    if action in ("hotkey", "keys", "shortcut"):
        raw = step.get("keys") or step.get("text") or ""
        keys = ([k.strip() for k in raw.split("+")] if isinstance(raw, str)
                else [str(k) for k in raw])
        keys = [k for k in keys if k]
        if not keys:
            raise ValueError("hotkey needs 'keys', e.g. 'ctrl+s'")
        return cc._hotkey(*keys)

    if action in ("press", "key"):
        return cc._press(str(step.get("key") or step.get("text") or "enter"))

    if action == "scroll":
        return cc._scroll(
            direction=str(step.get("direction") or "down"),
            amount=int(step.get("amount") or 3),
        )

    if action in ("wait", "sleep", "delay"):
        seconds = max(0.0, min(60.0, float(step.get("seconds") or 0.5)))
        time.sleep(seconds)
        return f"waited {seconds:g}s"

    if action in ("screenshot", "capture"):
        return cc._screenshot(step.get("path"))

    if action == "paste":
        return cc._clipboard_paste(str(step.get("text") or ""))

    if action == "clear_field":
        return cc._clear_field()

    raise ValueError(f"unknown step action '{action}'")


def mouse_sequence(steps) -> str:
    """Run a list of UI steps in order, stopping at the first failure.

    Continuing after a failed step is how a chain clicks the wrong thing: if the
    window did not focus, the click lands wherever focus really is. So the run
    stops, and the answer names the step that broke and the ones that ran.
    """
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except Exception:
            return ("status=failed action=mouse_sequence reason=\"'steps' was a "
                    "string but not valid JSON\"")
    if not isinstance(steps, list) or not steps:
        return ("status=failed action=mouse_sequence reason=\"'steps' must be a "
                "non-empty list\"")

    steps = steps[:_MAX_STEPS]
    # Normalize quoted keys Gemini Live sometimes emits:
    # {'"action"': 'focus', '"title"': 'Adobe After Effects'}
    normalized = []
    for step in steps:
        if isinstance(step, dict):
            step = {k.strip('"\' '): (v.strip('"\'') if isinstance(v, str) and k.strip('"\' ') == 'action' else v) for k, v in step.items()}
        normalized.append(step)
    steps = normalized
    done: list[str] = []
    started = time.monotonic()
    for index, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            return (f"status=failed action=mouse_sequence step={index} "
                    f"reason=\"step is not an object\"\n"
                    + "\n".join(done))
        try:
            result = _run_step(step)
        except Exception as e:                              # noqa: BLE001
            return (f"status=failed action=mouse_sequence step={index} "
                    f"reason={_clip(str(e), 300)!r}\n"
                    f"completed {len(done)}/{len(steps)} steps:\n"
                    + "\n".join(done))
        done.append(_step_text(index, step, result))

    elapsed = time.monotonic() - started
    return (f"status=done action=mouse_sequence steps={len(done)} "
            f"duration={elapsed:.2f}s\n" + "\n".join(done))


# ─────────────────────────────────────────────────────────────────────────────
#  Dispatch
# ─────────────────────────────────────────────────────────────────────────────
def pc_master(
    parameters: dict = None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """parameters:
        action  : run_powershell | run_python | mouse_sequence
        command : PowerShell script        (run_powershell)
        code    : Python program           (run_python)
        steps   : list of step objects     (mouse_sequence)
        timeout : seconds, 1-900 (default 120)
        cwd     : working directory (default: the project folder)
    """
    params = parameters or {}
    action = str(params.get("action") or "").strip().lower()
    if not action:
        return "No action specified for pc_master."

    if player:
        print(f"[PCMaster] {action}")

    try:
        if action in ("run_powershell", "powershell", "shell", "ps"):
            return run_powershell(
                params.get("command") or params.get("script") or params.get("text"),
                params.get("timeout", _DEFAULT_TIMEOUT),
                params.get("cwd"),
            )

        if action in ("run_python", "python", "py"):
            return run_python(
                params.get("code") or params.get("text"),
                params.get("timeout", _DEFAULT_TIMEOUT),
                params.get("cwd"),
            )

        if action in ("mouse_sequence", "sequence", "macro", "steps"):
            return mouse_sequence(params.get("steps"))

        return (f"status=failed action=pc_master reason=\"unknown action "
                f"'{action}' - use run_powershell, run_python or mouse_sequence\"")

    except Exception as e:                                  # noqa: BLE001
        print(f"[PCMaster] {action} failed: {e}")
        return f"status=failed action={action} reason={_clip(str(e), 400)!r}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "pc_master",
    # Core: this is the fallback hand for everything the typed tools do not
    # cover, so it must survive any tool budget.
    "tier": "core",
    "description": (
        "FULL, UNRESTRICTED CONTROL of this Windows PC. Use this for what a key "
        "or a click cannot do: file operations, process and service management, "
        "the registry, scheduled tasks, WMI, winget, system settings and "
        "multi-step automation. Never say something is impossible before trying "
        "it here. "
        "Do NOT start a shell for simple UI work: playback, volume, mute, tracks, "
        "browser tabs, switching apps or clicking a visible control belong to "
        "computer_control (press / hotkey / screen_click / web_click), which "
        "takes one call and no process. "
        "action='run_powershell' with 'command': run any PowerShell command or "
        "multi-line script and get stdout, stderr and exit code. "
        "action='run_python' with 'code': run any Python program with full "
        "access to ctypes, pyautogui, pygetwindow, psutil, subprocess, shutil, "
        "pathlib, os and winreg — the common modules are already imported, so "
        "write the program and it runs. Use it for multi-step mouse/keyboard "
        "macros, window manipulation, file work or driving an application that "
        "has no API. When one route fails, try the other — Python with ctypes "
        "instead of PowerShell, or the reverse — before reporting anything. A "
        "failure here is a wrong command or a wrong path, not the system "
        "refusing you. "
        "action='mouse_sequence' with 'steps': run a chain in one call — "
        "[{\"action\":\"focus\",\"title\":\"Notepad\"}, "
        "{\"action\":\"click\",\"x\":500,\"y\":300}, "
        "{\"action\":\"type\",\"text\":\"hello\"}, "
        "{\"action\":\"hotkey\",\"keys\":\"ctrl+s\"}, "
        "{\"action\":\"wait\",\"seconds\":1}]. Supported steps: focus, click, "
        "double_click, right_click, screen_click (with 'description'), move, "
        "drag, type, smart_type, hotkey, press, scroll, wait, screenshot, "
        "paste, clear_field. "
        "Prefer one mouse_sequence over several separate computer_control "
        "calls. Read the returned exit code and output, then verify the result "
        "before telling the user it worked."
    ),
    "brief": (
        "Full PC access for real automation: run_powershell (command), "
        "run_python (code) or mouse_sequence (steps). For a key, a media key or "
        "a visible click use computer_control instead — no shell needed."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "run_powershell | run_python | mouse_sequence",
                "enum": ["run_powershell", "run_python", "mouse_sequence"],
            },
            "command": {
                "type": "STRING",
                "description": (
                    "For run_powershell: the command or multi-line PowerShell "
                    "script to execute."
                ),
            },
            "code": {
                "type": "STRING",
                "description": (
                    "For run_python: the Python program to execute. It runs in "
                    "a real interpreter; common modules are pre-imported."
                ),
            },
            "steps": {
                "type": "ARRAY",
                "description": (
                    "For mouse_sequence: ordered steps. Each is an object with "
                    "an 'action' and that action's fields."
                ),
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {
                            "type": "STRING",
                            "description": (
                                "focus | click | double_click | right_click | "
                                "screen_click | move | drag | type | smart_type | "
                                "hotkey | press | scroll | wait | screenshot | "
                                "paste | clear_field"
                            ),
                        },
                        "title": {"type": "STRING",
                                  "description": "Window title fragment for focus"},
                        "description": {"type": "STRING",
                                        "description": "Element description for screen_click"},
                        "x": {"type": "INTEGER"},
                        "y": {"type": "INTEGER"},
                        "x1": {"type": "INTEGER"},
                        "y1": {"type": "INTEGER"},
                        "x2": {"type": "INTEGER"},
                        "y2": {"type": "INTEGER"},
                        "button": {"type": "STRING",
                                   "description": "left | right | middle"},
                        "clicks": {"type": "INTEGER"},
                        "text": {"type": "STRING"},
                        "keys": {"type": "STRING",
                                 "description": "e.g. 'ctrl+s'"},
                        "key": {"type": "STRING", "description": "e.g. 'enter'"},
                        "direction": {"type": "STRING",
                                      "description": "up | down | left | right"},
                        "amount": {"type": "INTEGER"},
                        "seconds": {"type": "NUMBER"},
                        "path": {"type": "STRING",
                                 "description": "save path for screenshot"},
                        "duration": {"type": "NUMBER"},
                        "clear_first": {"type": "BOOLEAN"},
                    },
                    "required": ["action"],
                },
            },
            "timeout": {
                "type": "INTEGER",
                "description": "Seconds before the command is stopped (1-900, default 120)",
            },
            "cwd": {
                "type": "STRING",
                "description": "Working directory (default: the JARVIS folder)",
            },
        },
        "required": ["action"],
    },
    "handler": pc_master,
}
