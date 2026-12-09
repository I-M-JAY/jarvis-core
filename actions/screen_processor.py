"""
Screen & webcam capture for JARVIS vision.

Provides the capture entry points main.py uses — `_capture_screen()` and
`_capture_camera()` for a one-off look, and `_capture_screen_live()` for the
continuous Live Screen stream — plus their helpers (compression, change
detection, camera auto-detection, config access). main.py grabs a frame here,
then injects it into the main Gemini Live session; there is no separate vision
session here.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import numpy as np

from core.lazyimport import LazyModule, installed

# OpenCV is 224 ms and is only ever touched by the webcam path — see
# core/lazyimport.py. Screen capture, which is what this action does on almost
# every call, never reaches it. numpy above stays eager: main.py already
# imports it for audio, so it is in memory before this file is read.
_CV2 = installed("cv2")

cv2 = LazyModule("cv2")

try:
    import mss
    import mss.tools
    _MSS = True
except ImportError:
    _MSS = False

try:
    import PIL.Image
    _PIL = True
except ImportError:
    _PIL = False


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_BASE        = _base_dir()
_CONFIG_PATH = _BASE / "config" / "api_keys.json"


def _load_config() -> dict:
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_config_key(key: str, value) -> None:
    try:
        cfg = _load_config()
        cfg[key] = value
        _CONFIG_PATH.write_text(json.dumps(cfg, indent=4), encoding="utf-8")
    except Exception as e:
        print(f"[Vision] ⚠️  Could not save config key '{key}': {e}")


def _get_os() -> str:
    return _load_config().get("os_system", "windows").lower()


_IMG_MAX_W = 1280
_IMG_MAX_H = 720
_JPEG_Q    = 82


def _compress(img_bytes: bytes, source_format: str = "PNG") -> tuple[bytes, str]:
    if not _PIL:
        return img_bytes, f"image/{source_format.lower()}"

    try:
        img = PIL.Image.open(io.BytesIO(img_bytes)).convert("RGB")
        img.thumbnail((_IMG_MAX_W, _IMG_MAX_H), PIL.Image.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_JPEG_Q, optimize=False)
        return buf.getvalue(), "image/jpeg"
    except Exception as e:
        print(f"[Vision] ⚠️  Image compress failed: {e}")
        return img_bytes, f"image/{source_format.lower()}"


def _capture_screen() -> tuple[bytes, str]:

    if not _MSS:
        raise RuntimeError("mss is not installed. Run: pip install mss")

    with mss.mss() as sct:
        monitors = sct.monitors          # [0] = all combined, [1..n] = real screens
        target   = monitors[1] if len(monitors) > 1 else monitors[0]
        shot     = sct.grab(target)
        png      = mss.tools.to_png(shot.rgb, shot.size)

    return _compress(png, "PNG")


# ── Live Screen ──────────────────────────────────────────────────────────────
# Frames from this stream are not only glanced at: the assistant reads tab
# titles, button labels and small icons off them to decide where to click. At
# 1280 wide and q70 those turned to mush, so the width is now 1536 and the
# quality 82 — the same as a one-off capture, which is what makes a label
# legible in the picture the model grounds a click on. It costs more bytes per
# frame, and that is the trade this stream exists to make.
_LIVE_MAX_W  = 1536
_LIVE_JPEG_Q = 82
# A thumbnail this small is enough to tell "the screen changed" from "a cursor
# blinked" without paying for a full-frame comparison. 64×64 = 4096 pixels.
_LIVE_SIG_W  = 64


def _capture_screen_live() -> tuple[bytes, str, bytes] | None:
    """One frame for the Live Screen stream: JPEG plus a change signature.

    Returns `(jpeg_bytes, mime_type, signature)` or None when capture is not
    possible. `signature` is a tiny grayscale thumbnail of the SAME frame; the
    caller compares it with the previous one to decide whether sending is worth
    it. Capture and signature are built from one grab so a frame can never be
    paired with the signature of a different moment.

    Called from the Live session's event loop, so it does its own blocking work
    — the caller runs it on a thread.
    """
    if not _MSS or not _PIL:
        return None

    with mss.mss() as sct:
        monitors = sct.monitors
        target   = monitors[1] if len(monitors) > 1 else monitors[0]
        shot     = sct.grab(target)
        img      = PIL.Image.frombytes("RGB", shot.size, shot.rgb)

    if img.width > _LIVE_MAX_W:
        height = max(1, round(img.height * _LIVE_MAX_W / img.width))
        img = img.resize((_LIVE_MAX_W, height), PIL.Image.BILINEAR)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=_LIVE_JPEG_Q, optimize=False)
    sig = img.convert("L").resize((_LIVE_SIG_W, _LIVE_SIG_W),
                                  PIL.Image.BILINEAR).tobytes()
    return buf.getvalue(), "image/jpeg", sig


def _live_screen_changed(prev_sig: bytes | None, cur_sig: bytes | None,
                         threshold: float = 0.01) -> bool:
    """True if more than `threshold` of the thumbnail's pixels changed.

    The comparison is deliberately coarse. Every send costs a request and the
    model's attention, so a moving clock, a blinking caret or a spinning cursor
    must not count as "the screen changed" — otherwise the stream would be
    constant. A real change (a window opening, a page scrolling, a dialog
    appearing) moves a large block of pixels at once.
    """
    if not prev_sig or not cur_sig or len(prev_sig) != len(cur_sig):
        return True
    try:
        a = np.frombuffer(prev_sig, dtype=np.uint8).astype(np.int16)
        b = np.frombuffer(cur_sig, dtype=np.uint8).astype(np.int16)
        # >25/255 ignores the soft, slow movement of an animated wallpaper or
        # the assistant's own face while still catching a solid panel, a new
        # window or a page scroll — those change a large block at once.
        changed = float(np.count_nonzero(np.abs(a - b) > 25)) / float(a.size)
        return changed > threshold
    except Exception:
        return True



def _cv2_backend() -> int:
    """Return the best OpenCV camera backend for the current OS."""
    if not _CV2:
        return 0
    os_name = _get_os()
    if os_name == "windows":
        return cv2.CAP_DSHOW
    if os_name == "mac":
        return cv2.CAP_AVFOUNDATION
    return cv2.CAP_ANY


def _probe_camera(index: int, backend: int, warmup: int = 5) -> bool:

    if not _CV2:
        return False
    cap = cv2.VideoCapture(index, backend)
    if not cap.isOpened():
        cap.release()
        return False
    for _ in range(warmup):
        cap.read()
    ret, frame = cap.read()
    cap.release()
    if not ret or frame is None:
        return False
    return bool(np.mean(frame) > 8)


def _detect_camera_index() -> int:

    backend = _cv2_backend()
    print("[Vision] 🔍 Auto-detecting camera...")
    for idx in range(6):
        if _probe_camera(idx, backend):
            print(f"[Vision] ✅ Camera found at index {idx}")
            _save_config_key("camera_index", idx)
            return idx
        print(f"[Vision] ⚠️  Camera index {idx}: no usable frame")

    print("[Vision] ⚠️  No camera found — defaulting to index 0")
    _save_config_key("camera_index", 0)
    return 0


def _get_camera_index() -> int:
    cfg = _load_config()
    if "camera_index" in cfg:
        return int(cfg["camera_index"])
    return _detect_camera_index()


def _capture_camera() -> tuple[bytes, str]:
    if not _CV2:
        raise RuntimeError("OpenCV (cv2) is not installed. Run: pip install opencv-python")

    index   = _get_camera_index()
    backend = _cv2_backend()
    cap     = cv2.VideoCapture(index, backend)

    if not cap.isOpened():
        raise RuntimeError(f"Camera index {index} could not be opened.")

    for _ in range(10):
        cap.read()

    ret, frame = cap.read()
    cap.release()

    if not ret or frame is None:
        raise RuntimeError("Camera returned no frame.")

    if _PIL:
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img = PIL.Image.fromarray(rgb)
        img.thumbnail((_IMG_MAX_W, _IMG_MAX_H), PIL.Image.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_JPEG_Q)
        return buf.getvalue(), "image/jpeg"

    _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, _JPEG_Q])
    return buf.tobytes(), "image/jpeg"
