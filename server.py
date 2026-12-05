"""
TabDraw host for Windows 11.

Streams one of your PC monitors to a tablet's browser and turns S Pen strokes
from the tablet into real Windows pen input (pressure, tilt, side button).
Krita, Photoshop, Clip Studio and OneNote then see it as a pen tablet.

Run:  start.bat  (starts a private hotspot and shows QR codes to pair the tablet)
"""
import argparse
import asyncio
import ctypes
import io
import json
import socket
import sys
import struct
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path

from aiohttp import WSMsgType, web
import numpy as np
from PIL import Image

import pairing
from hotspot import Hotspot
from overlay import Overlay

IS_WIN = sys.platform == "win32"

# Use physical pixels so captured image and injected coordinates line up on scaled displays.
if IS_WIN:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor DPI aware
    except Exception:
        ctypes.windll.user32.SetProcessDPIAware()

import mss  # noqa: E402  (import after DPI awareness is set)

MSS = getattr(mss, "MSS", None) or mss.mss  # newer mss renamed the class

HERE = Path(__file__).resolve().parent

# --------------------------------------------------------------------------- #
#  Windows synthetic pen input (InjectSyntheticPointerInput, Windows 10 1809+) #
# --------------------------------------------------------------------------- #
PT_PEN = 3
POINTER_FEEDBACK_DEFAULT = 1

POINTER_FLAG_INRANGE = 0x00002
POINTER_FLAG_INCONTACT = 0x00004
POINTER_FLAG_FIRSTBUTTON = 0x00010
POINTER_FLAG_DOWN = 0x10000
POINTER_FLAG_UPDATE = 0x20000
POINTER_FLAG_UP = 0x40000

POINTER_CHANGE_NONE = 0
POINTER_CHANGE_FIRSTBUTTON_DOWN = 1
POINTER_CHANGE_FIRSTBUTTON_UP = 2

PEN_FLAG_INVERTED = 0x2
PEN_FLAG_ERASER = 0x4
PEN_MASK_PRESSURE = 0x1
PEN_MASK_TILT_X = 0x4
PEN_MASK_TILT_Y = 0x8


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int32), ("top", ctypes.c_int32),
                ("right", ctypes.c_int32), ("bottom", ctypes.c_int32)]


class POINTER_INFO(ctypes.Structure):
    _fields_ = [
        ("pointerType", ctypes.c_uint32),
        ("pointerId", ctypes.c_uint32),
        ("frameId", ctypes.c_uint32),
        ("pointerFlags", ctypes.c_uint32),
        ("sourceDevice", ctypes.c_void_p),
        ("hwndTarget", ctypes.c_void_p),
        ("ptPixelLocation", POINT),
        ("ptHimetricLocation", POINT),
        ("ptPixelLocationRaw", POINT),
        ("ptHimetricLocationRaw", POINT),
        ("dwTime", ctypes.c_uint32),
        ("historyCount", ctypes.c_uint32),
        ("InputData", ctypes.c_int32),
        ("dwKeyStates", ctypes.c_uint32),
        ("PerformanceCount", ctypes.c_uint64),
        ("ButtonChangeType", ctypes.c_int),
    ]


class POINTER_PEN_INFO(ctypes.Structure):
    _fields_ = [
        ("pointerInfo", POINTER_INFO),
        ("penFlags", ctypes.c_uint32),
        ("penMask", ctypes.c_uint32),
        ("pressure", ctypes.c_uint32),
        ("rotation", ctypes.c_uint32),
        ("tiltX", ctypes.c_int32),
        ("tiltY", ctypes.c_int32),
    ]


class POINTER_TOUCH_INFO(ctypes.Structure):
    _fields_ = [
        ("pointerInfo", POINTER_INFO),
        ("touchFlags", ctypes.c_uint32),
        ("touchMask", ctypes.c_uint32),
        ("rcContact", RECT),
        ("rcContactRaw", RECT),
        ("orientation", ctypes.c_uint32),
        ("pressure", ctypes.c_uint32),
    ]


class _PTI_UNION(ctypes.Union):
    _fields_ = [("touchInfo", POINTER_TOUCH_INFO), ("penInfo", POINTER_PEN_INFO)]


class POINTER_TYPE_INFO(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_uint32), ("u", _PTI_UNION)]


POINTER_FLAG_NEW = 0x00001
POINTER_FLAG_PRIMARY = 0x02000
PT_TOUCH = 2
FLAG_NAMES = [(0x1, "NEW"), (0x2, "INRANGE"), (0x4, "INCONTACT"), (0x10, "FIRSTBUTTON"),
              (0x2000, "PRIMARY"), (0x10000, "DOWN"), (0x20000, "UPDATE"), (0x40000, "UP")]


def flag_str(f):
    return "|".join(n for b, n in FLAG_NAMES if f & b) or "0"


_U32 = None


def _user32():
    """CreateSyntheticPointerDevice / InjectSyntheticPointerInput (Windows 10 1809+)."""
    global _U32
    if _U32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.CreateSyntheticPointerDevice.restype = ctypes.c_void_p
        u.CreateSyntheticPointerDevice.argtypes = [ctypes.c_uint32, ctypes.c_ulong, ctypes.c_uint32]
        u.InjectSyntheticPointerInput.restype = wintypes.BOOL
        u.InjectSyntheticPointerInput.argtypes = [ctypes.c_void_p, ctypes.POINTER(POINTER_TYPE_INFO),
                                                  ctypes.c_uint32]
        _U32 = u
    return _U32


class _FailLog:
    """Prints the first few injection failures in detail, then a running count."""

    def __init__(self, name):
        self.name, self.n = name, 0

    def __call__(self, what):
        self.n += 1
        if self.n <= 5:
            print(f"[{self.name}] Windows rejected {what} (error {ctypes.get_last_error()})")
        elif self.n in (20, 100, 1000):
            print(f"[{self.name}] {self.n} events rejected so far")


class PenInjector:
    """
    One synthetic pen. Tracks hover/contact state and adapts if this Windows build
    rejects some event shapes (seen as error 87 = invalid parameter).
    """

    def __init__(self):
        self.in_contact = False
        self.in_range = False
        self.eraser = False
        self.last = (0, 0)
        self.fail = _FailLog("pen")
        self.need_new = None      # does entering range need POINTER_FLAG_NEW? learnt at runtime
        self.leave_ok = True      # can we take the pen out of range? learnt at runtime
        self.dev = None
        if not IS_WIN:
            print("[pen] Not on Windows: pen events will be logged, not injected.")
            return
        self.dev = _user32().CreateSyntheticPointerDevice(PT_PEN, 1, POINTER_FEEDBACK_DEFAULT)
        if not self.dev:
            raise OSError(f"CreateSyntheticPointerDevice(pen) failed (error {ctypes.get_last_error()})")

    def _send(self, x, y, flags, pressure=0, tilt_x=0, tilt_y=0, change=POINTER_CHANGE_NONE, what=""):
        self.last = (x, y)
        if self.dev is None:
            return True
        info = POINTER_TYPE_INFO()
        info.type = PT_PEN
        pen = info.penInfo
        pi = pen.pointerInfo
        pi.pointerType = PT_PEN
        pi.pointerId = 0
        pi.pointerFlags = flags | POINTER_FLAG_PRIMARY
        pi.ptPixelLocation = POINT(x, y)
        pi.ButtonChangeType = change
        # Eraser = the "flipped pen" that Windows Ink apps (PowerPoint, OneNote, Krita) understand.
        if self.eraser:
            pen.penFlags = PEN_FLAG_INVERTED | (PEN_FLAG_ERASER if flags & POINTER_FLAG_INCONTACT else 0)
        pen.penMask = PEN_MASK_PRESSURE | PEN_MASK_TILT_X | PEN_MASK_TILT_Y
        pen.pressure = max(0, min(1024, pressure)) if flags & POINTER_FLAG_INCONTACT else 0
        pen.tiltX = max(-90, min(90, tilt_x))
        pen.tiltY = max(-90, min(90, tilt_y))
        ok = bool(_user32().InjectSyntheticPointerInput(self.dev, ctypes.byref(info), 1))
        if not ok and what:
            self.fail(f"{what} [{flag_str(pi.pointerFlags)}, pressure {pen.pressure}]")
        return ok

    def _enter(self, x, y, flags, pressure, tx, ty, change, what):
        """First event after being out of range. Some builds want POINTER_FLAG_NEW here."""
        if self.need_new is None:
            if self._send(x, y, flags, pressure, tx, ty, change):
                self.need_new = False
                return
            if self._send(x, y, flags | POINTER_FLAG_NEW, pressure, tx, ty, change, what + " (with NEW)"):
                self.need_new = True
                print("[pen] note: this Windows wants a NEW flag when the pen arrives; adapted")
            return
        extra = POINTER_FLAG_NEW if self.need_new else 0
        self._send(x, y, flags | extra, pressure, tx, ty, change, what)

    def event(self, kind, x, y, p, tx, ty, eraser):
        pressure = max(1, int(p * 1024))
        base = POINTER_FLAG_INRANGE
        if eraser != self.eraser and not self.in_contact:
            # Windows reads pen-vs-eraser when the pen comes into range, so leave and re-enter.
            self.release()
            self.eraser = eraser
        if kind == "d":
            if self.in_contact:   # missed an "up": close the old stroke first
                self._send(x, y, base | POINTER_FLAG_UP, change=POINTER_CHANGE_FIRSTBUTTON_UP, what="pen up (recover)")
            flags = base | POINTER_FLAG_INCONTACT | POINTER_FLAG_DOWN | POINTER_FLAG_FIRSTBUTTON
            if self.in_range:
                self._send(x, y, flags, pressure, tx, ty, POINTER_CHANGE_FIRSTBUTTON_DOWN, "pen down")
            else:
                self._enter(x, y, flags, pressure, tx, ty, POINTER_CHANGE_FIRSTBUTTON_DOWN, "pen down")
            self.in_contact = self.in_range = True
        elif kind == "m":
            if self.in_contact:
                self._send(x, y, base | POINTER_FLAG_INCONTACT | POINTER_FLAG_UPDATE | POINTER_FLAG_FIRSTBUTTON,
                           pressure, tx, ty, what="pen move")
            elif self.in_range:
                self._send(x, y, base | POINTER_FLAG_UPDATE, 0, tx, ty, what="pen hover")
            else:
                self._enter(x, y, base | POINTER_FLAG_UPDATE, 0, tx, ty, POINTER_CHANGE_NONE, "pen hover (arrive)")
                self.in_range = True
        elif kind == "u":
            if self.in_contact:
                self.in_contact = False
                self._send(x, y, base | POINTER_FLAG_UP, 0, tx, ty, POINTER_CHANGE_FIRSTBUTTON_UP, "pen up")
        elif kind == "l":
            self.release()

    def release(self):
        """Lift the pen and take it out of range (on leave or disconnect)."""
        x, y = self.last
        if self.in_contact:
            self.in_contact = False
            self._send(x, y, POINTER_FLAG_INRANGE | POINTER_FLAG_UP, change=POINTER_CHANGE_FIRSTBUTTON_UP,
                       what="pen up (release)")
        if self.in_range and self.leave_ok:
            if not self._send(x, y, POINTER_FLAG_UPDATE):
                self.leave_ok = False   # this build doesn't accept "out of range"; just stop sending it
                print("[pen] note: Windows doesn't accept 'pen left' here; the pen cursor will just stay put")
        self.in_range = False


class TouchInjector:
    """
    Up to 10 fingers as real Windows touch: tap, drag, two-finger scroll, pinch-zoom.
    Windows wants every active finger in every injected frame.
    """
    MAX = 10

    def __init__(self):
        self.contacts = {}     # slot -> (x, y)
        self.slots = {}        # browser pointerId -> slot
        self.primary = None
        self.need_new = None
        self.fail = _FailLog("touch")
        self.dev = None
        if not IS_WIN:
            return
        self.dev = _user32().CreateSyntheticPointerDevice(PT_TOUCH, self.MAX, POINTER_FEEDBACK_DEFAULT)
        if not self.dev:
            raise OSError(f"CreateSyntheticPointerDevice(touch) failed (error {ctypes.get_last_error()})")

    def _inject(self, changed, changed_flags, log=True):
        n = len(self.contacts)
        if n == 0 or self.dev is None:
            return True
        arr = (POINTER_TYPE_INFO * n)()
        for i, (slot, (x, y)) in enumerate(self.contacts.items()):
            info = arr[i]
            info.type = PT_TOUCH
            pi = info.touchInfo.pointerInfo
            pi.pointerType = PT_TOUCH
            pi.pointerId = slot
            pi.ptPixelLocation = POINT(x, y)
            f = changed_flags if slot == changed else (POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT | POINTER_FLAG_UPDATE)
            if slot == self.primary:
                f |= POINTER_FLAG_PRIMARY
            pi.pointerFlags = f
        ok = bool(_user32().InjectSyntheticPointerInput(self.dev, arr, n))
        if not ok and log:
            self.fail(f"touch frame ({n} finger(s), changed {flag_str(changed_flags)})")
        return ok

    def event(self, kind, bid, x, y):
        if kind == "d":
            if bid in self.slots or len(self.contacts) >= self.MAX:
                return
            free = next(s for s in range(self.MAX) if s not in self.contacts)
            self.slots[bid] = free
            self.contacts[free] = (x, y)
            if self.primary is None:
                self.primary = free
            down = POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT | POINTER_FLAG_DOWN
            if self.need_new is None:   # learn once whether this Windows wants NEW on touch-down
                if self._inject(free, down, log=False):
                    self.need_new = False
                elif self._inject(free, down | POINTER_FLAG_NEW):
                    self.need_new = True
            else:
                self._inject(free, down | (POINTER_FLAG_NEW if self.need_new else 0))
        elif kind == "m":
            slot = self.slots.get(bid)
            if slot is None:
                return
            self.contacts[slot] = (x, y)
            self._inject(slot, POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT | POINTER_FLAG_UPDATE)
        elif kind in ("u", "c"):
            slot = self.slots.pop(bid, None)
            if slot is None:
                return
            if kind == "u":
                self.contacts[slot] = (x, y)   # a cancel keeps the last real position
            self._inject(slot, POINTER_FLAG_UP | (0x8000 if kind == "c" else 0))  # 0x8000 = CANCELED
            del self.contacts[slot]
            if slot == self.primary:
                self.primary = None

    def release(self):
        for bid in list(self.slots):
            slot = self.slots[bid]
            x, y = self.contacts.get(slot, (0, 0))
            self.event("c", bid, x, y)


# --------------------------------------------------------------------------- #
#  Keyboard shortcuts for the tablet toolbar                                   #
# --------------------------------------------------------------------------- #
# Only keys that mean the same thing in (almost) every app.
VK_CONTROL, VK_PRIOR, VK_NEXT, VK_Z = 0x11, 0x21, 0x22, 0x5A   # PRIOR/NEXT = Page Up/Down
VK_LWIN, VK_TAB, VK_D, VK_ESCAPE, VK_L, VK_F5 = 0x5B, 0x09, 0x44, 0x1B, 0x4C, 0x74
EXTENDED = {VK_PRIOR, VK_NEXT, VK_LWIN}
SHORTCUTS = {
    "undo": [VK_CONTROL, VK_Z],   # Paint, Office, Krita, Photoshop...
    # Page Up/Down rather than arrows: after a tap, Acrobat turns arrows into a text cursor,
    # but Page Up/Down always change the page (also in PowerPoint slide shows and browsers).
    "prev": [VK_PRIOR],
    "next": [VK_NEXT],
    "pdf": [VK_CONTROL, VK_L],      # Acrobat: full screen
    "ppt": [VK_F5],                 # PowerPoint: start slide show from the beginning
    "esc": [VK_ESCAPE],              # leave full screen / slide show (Acrobat, PowerPoint)
    "taskview": [VK_LWIN, VK_TAB],   # 3-finger swipe up in Cursor mode
    "desktop": [VK_LWIN, VK_D],      # 3-finger swipe down in Cursor mode
}


def press_combo(name):
    keys = SHORTCUTS.get(name)
    if not keys:
        return
    if not IS_WIN:
        print(f"[keys] {name}")
        return
    kb = ctypes.windll.user32.keybd_event
    for k in keys:
        kb(k, 0, 1 if k in EXTENDED else 0, 0)
    for k in reversed(keys):
        kb(k, 0, (1 if k in EXTENDED else 0) | 2, 0)  # KEYEVENTF_KEYUP


# --------------------------------------------------------------------------- #
#  Mouse for Cursor (touchpad) mode                                            #
# --------------------------------------------------------------------------- #
MOUSEEVENTF = {"move": 0x0001, "left_down": 0x0002, "left_up": 0x0004, "right_down": 0x0008,
               "right_up": 0x0010, "middle_down": 0x0020, "middle_up": 0x0040, "wheel": 0x0800,
               "hwheel": 0x1000, "virtualdesk": 0x4000, "absolute": 0x8000}


class Mouse:
    """Moves and clicks the real Windows mouse. Deltas arrive as fractions of the monitor width."""

    def __init__(self, mon):
        self.mon = mon
        self.fx = self.fy = 0.0          # sub-pixel leftovers so slow moves aren't lost
        self.wx = self.wy = 0.0          # wheel leftovers
        self.zoom_acc = 0.0
        self.held = set()
        self.fake = [mon["left"] + mon["width"] // 2, mon["top"] + mon["height"] // 2]
        if IS_WIN:
            u = ctypes.windll.user32
            self._u = u
            self.vx, self.vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
            self.vw, self.vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)

    def pos(self):
        if not IS_WIN:
            return tuple(self.fake)
        pt = POINT()
        self._u.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

    def _ev(self, flags, data=0, x=0, y=0):
        if IS_WIN:
            self._u.mouse_event(flags, x, y, ctypes.c_uint32(data & 0xFFFFFFFF).value, 0)

    def move(self, dxn, dyn):
        w = self.mon["width"]
        self.fx += dxn * w
        self.fy += dyn * w
        dx, dy = int(self.fx), int(self.fy)
        self.fx -= dx
        self.fy -= dy
        if not dx and not dy:
            return
        x, y = self.pos()
        x, y = x + dx, y + dy
        if not IS_WIN:
            self.fake = [x, y]
            return
        x = max(self.vx, min(self.vx + self.vw - 1, x))
        y = max(self.vy, min(self.vy + self.vh - 1, y))
        ax = round((x - self.vx) * 65535 / max(1, self.vw - 1))
        ay = round((y - self.vy) * 65535 / max(1, self.vh - 1))
        self._ev(MOUSEEVENTF["move"] | MOUSEEVENTF["absolute"] | MOUSEEVENTF["virtualdesk"], 0, ax, ay)

    def button(self, b, down):
        if b not in ("left", "right", "middle"):
            return
        (self.held.add if down else self.held.discard)(b)
        self._ev(MOUSEEVENTF[f"{b}_{'down' if down else 'up'}"])
        if not IS_WIN:
            print(f"[mouse] {b} {'down' if down else 'up'}")

    def click(self, b):
        self.button(b, True)
        self.button(b, False)

    def scroll(self, dx, dy):
        """dx/dy: wheel units (120 = one notch). Natural direction is decided on the tablet."""
        self.wx += dx
        self.wy += dy
        iy, ix = int(self.wy), int(self.wx)
        self.wy -= iy
        self.wx -= ix
        if iy:
            self._ev(MOUSEEVENTF["wheel"], iy)
        if ix:
            self._ev(MOUSEEVENTF["hwheel"], ix)
        if not IS_WIN and (ix or iy):
            print(f"[mouse] scroll {ix},{iy}")

    def zoom(self, steps):
        """Ctrl + wheel, one notch per step (pinch)."""
        if not steps:
            return
        if IS_WIN:
            kb = self._u.keybd_event
            kb(VK_CONTROL, 0, 0, 0)
            self._ev(MOUSEEVENTF["wheel"], 120 * steps)
            kb(VK_CONTROL, 0, 2, 0)
        else:
            print(f"[mouse] zoom {steps}")

    def release(self):
        for b in list(self.held):
            self.button(b, False)


# --------------------------------------------------------------------------- #
#  Screen capture                                                              #
# --------------------------------------------------------------------------- #
class Capturer:
    """
    Grabs one monitor and returns only what changed since the last frame,
    as small JPEG "patches": 8-byte header (x, y, frame_w, frame_h as uint16) + JPEG.
    A pen stroke usually changes a tiny area, so patches are a few KB and arrive fast.

    Fast path on Windows: dxcam (Desktop Duplication API) + simplejpeg (libjpeg-turbo).
    Fallback: mss + Pillow. Runs on a single worker thread.
    """
    FULL_FRAME_RATIO = 0.55   # if more than this much changed, send the whole frame
    ALIGN = 16                # JPEG block alignment avoids seams between patches

    def __init__(self, monitor_index, max_width, quality, use_dxcam=True):
        self.monitor_index = monitor_index
        self.max_width = max_width
        self.quality = quality
        self.use_dxcam = use_dxcam and IS_WIN
        self._local = threading.local()
        self.prev = None
        self.backend = None
        with MSS() as sct:
            mons = sct.monitors
            if monitor_index < 1 or monitor_index >= len(mons):
                raise SystemExit(f"Monitor {monitor_index} not found. Available: 1..{len(mons) - 1}")
            self.mon = dict(mons[monitor_index])
        w, h = self.mon["width"], self.mon["height"]
        self.scale = min(1.0, max_width / w)
        self.fw, self.fh = round(w * self.scale), round(h * self.scale)
        try:
            import simplejpeg
            self._sj = simplejpeg
        except ImportError:
            self._sj = None

    # ---------------- capture backends ----------------
    def _open(self):
        if self.backend:
            return
        if self.use_dxcam:
            try:
                self._cam = self._open_dxcam()
                self.backend = "dxcam"
                print(f"[capture] fast capture (dxcam), {'simplejpeg' if self._sj else 'Pillow'} encoder")
                return
            except Exception as e:  # noqa: BLE001
                print(f"[capture] dxcam unavailable ({e}); using mss")
        self.backend = "mss"
        print(f"[capture] mss capture, {'simplejpeg' if self._sj else 'Pillow'} encoder")

    def _open_dxcam(self):
        import dxcam
        m = self.mon
        factory = getattr(dxcam, "__factory", None)
        target = None
        if factory is not None:
            for d, outs in enumerate(factory.outputs):
                for o, out in enumerate(outs):
                    r = out.desc.DesktopCoordinates
                    if (r.left, r.top) == (m["left"], m["top"]):
                        target = (d, o)
        if target is None:
            raise RuntimeError("could not match monitor")
        cam = dxcam.create(device_idx=target[0], output_idx=target[1], output_color="BGRA")
        if (cam.width, cam.height) != (m["width"], m["height"]):
            raise RuntimeError("monitor size mismatch")
        return cam

    def _raw(self):
        """Returns (array HxWx4 BGRA, changed?) ."""
        if self.backend == "dxcam":
            f = self._cam.grab()
            if f is None:                       # Windows says nothing changed
                return self._last_raw, False
            self._last_raw = f
            return f, True
        if not hasattr(self._local, "sct"):
            self._local.sct = MSS()
        s = self._local.sct.grab(self.mon)
        arr = np.frombuffer(s.bgra, np.uint8).reshape(s.height, s.width, 4)
        return arr, True

    # ---------------- encode ----------------
    def _scaled(self, arr):
        if self.scale >= 1.0:
            return arr
        img = Image.frombuffer("RGBA", (arr.shape[1], arr.shape[0]), arr.tobytes(), "raw", "BGRA", 0, 1)
        img = img.resize((self.fw, self.fh), Image.BILINEAR)
        return np.asarray(img)[:, :, [2, 1, 0, 3]]  # back to BGRA

    def _jpeg(self, arr):
        arr = np.ascontiguousarray(arr)
        if self._sj is not None:
            return self._sj.encode_jpeg(arr, quality=self.quality, colorspace="BGRA",
                                        colorsubsampling="420", fastdct=True)
        img = Image.frombuffer("RGBA", (arr.shape[1], arr.shape[0]), arr.tobytes(), "raw", "BGRA", 0, 1)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "JPEG", quality=self.quality)
        return buf.getvalue()

    def grab(self, force=False):
        self._open()
        if self.backend == "dxcam" and not hasattr(self, "_last_raw"):
            self._last_raw = None
        raw, changed = self._raw()
        if raw is None:
            return None
        if not changed and not force:
            return None
        frame = self._scaled(raw)
        prev, self.prev = self.prev, frame
        h, w = frame.shape[:2]
        if force or prev is None or prev.shape != frame.shape:
            x0, y0, x1, y1 = 0, 0, w, h
        else:
            # compare as uint32 pixels: one comparison per pixel
            diff = frame.view(np.uint32)[:, :, 0] != prev.view(np.uint32)[:, :, 0]
            rows = np.flatnonzero(diff.any(axis=1))
            if rows.size == 0:
                return None
            cols = np.flatnonzero(diff[rows[0]:rows[-1] + 1].any(axis=0))
            a = self.ALIGN
            y0, y1 = rows[0] // a * a, min(h, -(-(rows[-1] + 1) // a) * a)
            x0, x1 = cols[0] // a * a, min(w, -(-(cols[-1] + 1) // a) * a)
            if (x1 - x0) * (y1 - y0) > self.FULL_FRAME_RATIO * w * h:
                x0, y0, x1, y1 = 0, 0, w, h
        header = struct.pack("<HHHH", x0, y0, w, h)
        return header + self._jpeg(frame[y0:y1, x0:x1])

    def to_screen(self, nx, ny):
        m = self.mon
        x = m["left"] + round(max(0.0, min(1.0, nx)) * (m["width"] - 1))
        y = m["top"] + round(max(0.0, min(1.0, ny)) * (m["height"] - 1))
        return x, y


# --------------------------------------------------------------------------- #
#  Web server                                                                  #
# --------------------------------------------------------------------------- #
def build_app(args, state):
    cap = Capturer(args.monitor, args.max_width, args.quality, use_dxcam=not args.no_dxcam)
    pen = PenInjector()
    mouse = Mouse(cap.mon)
    touch_dev = {"t": None}

    def get_touch():
        if touch_dev["t"] is None:
            try:
                touch_dev["t"] = TouchInjector()
            except OSError as e:
                print(f"[touch] {e}")
                return None
        return touch_dev["t"]
    client_html = (HERE / "client.html").read_text(encoding="utf-8")
    active = state.setdefault("active", {"ws": None})

    async def index(request):
        if request.query.get("token") != args.token:
            return web.Response(status=403, text="Wrong or missing token. Use the URL printed by TabDraw.")
        return web.Response(text=client_html, content_type="text/html")

    async def ws_handler(request):
        if request.query.get("token") != args.token:
            return web.Response(status=403)
        ws = web.WebSocketResponse(max_msg_size=0, compress=False, heartbeat=10)
        await ws.prepare(request)

        # Only one tablet at a time: a new connection replaces the old one.
        if active["ws"] is not None and not active["ws"].closed:
            await active["ws"].close()
        active["ws"] = ws
        print(f"[ws] tablet connected from {request.remote}")

        await ws.send_str(json.dumps({"t": "info", "w": cap.fw, "h": cap.fh}))
        loop = asyncio.get_running_loop()
        pool = ThreadPoolExecutor(max_workers=1)
        inflight = {"n": 0}
        can_send = asyncio.Event()
        can_send.set()
        interval = 1.0 / args.fps
        MAX_INFLIGHT = 2   # keep 2 patches on the way so the network never sits idle

        async def stream():
            force = True
            last_cur = None
            while not ws.closed:
                t0 = loop.time()
                if mode["cursor"]:   # the stream doesn't contain the mouse arrow; send where it is
                    cx, cy = mouse.pos()
                    if (cx, cy) != last_cur:
                        last_cur = (cx, cy)
                        m_ = cap.mon
                        await ws.send_str(json.dumps({"t": "cur", "x": round((cx - m_["left"]) / m_["width"], 5),
                                                      "y": round((cy - m_["top"]) / m_["height"], 5)}))
                else:
                    last_cur = None
                await can_send.wait()
                frame = await loop.run_in_executor(pool, cap.grab, force)
                force = False
                if frame is not None and not ws.closed:
                    inflight["n"] += 1
                    if inflight["n"] >= MAX_INFLIGHT:
                        can_send.clear()
                    await ws.send_bytes(frame)
                await asyncio.sleep(max(0.0, interval - (loop.time() - t0)))

        mode = {"ink": False, "tool": "pen", "pointer": True, "touch": False, "cursor": False}
        ov = state.get("overlay")

        def get_overlay():
            nonlocal ov
            if state.get("overlay") is None and not state.get("overlay_error"):
                o = Overlay(cap.mon)
                if o.error:
                    state["overlay_error"] = o.error
                    print(f"[overlay] {o.error}")
                else:
                    state["overlay"] = o
            ov = state.get("overlay")
            return ov

        streamer = asyncio.create_task(stream())
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                m = json.loads(msg.data)
                t = m.get("t")
                if t == "a":
                    inflight["n"] = max(0, inflight["n"] - 1)
                    can_send.set()
                elif t == "p":
                    ink = mode["ink"] and ov is not None
                    for kind, nx, ny, p, tx, ty, side in m["e"]:
                        x, y = cap.to_screen(nx, ny)
                        tool = "eraser" if side else mode["tool"]
                        # The laser always goes to the overlay: it shows a dot and never clicks apps.
                        if ink or (tool == "laser" and ov is not None):
                            ov.pen(kind, x, y, p, tool)
                        else:
                            pen.event(kind, x, y, p, int(tx), int(ty), tool == "eraser")
                            if mode["pointer"] and ov is not None:
                                ov.pen(kind, x, y, p, "apps-eraser" if tool == "eraser" else "apps-pen")
                elif t == "mode":
                    was_ink = mode["ink"]
                    was_touch, was_cursor = mode["touch"], mode["cursor"]
                    mode.update(ink=bool(m.get("ink")), tool=m.get("tool", "pen"),
                                pointer=bool(m.get("pointer", True)), touch=bool(m.get("touch")),
                                cursor=bool(m.get("cursor")) and not m.get("touch"))  # never both
                    if was_cursor and not mode["cursor"]:
                        mouse.release()
                    if was_touch and not mode["touch"] and touch_dev["t"] is not None:
                        touch_dev["t"].release()
                    if (mode["pointer"] or mode["tool"] == "laser") and not mode["ink"]:
                        get_overlay()  # pointer and laser need the transparent layer with Write off too
                        if mode["tool"] == "laser":
                            pen.release()
                    if ov is not None:
                        ov.set_pointer(mode["pointer"])
                    if mode["ink"]:
                        pen.release()
                        if get_overlay() is None:
                            mode["ink"] = False
                            await ws.send_str(json.dumps({"t": "msg", "text": "Screen ink unavailable: "
                                                          + state.get("overlay_error", "unknown error")}))
                        else:
                            ov.style(m.get("color", "#c00000"), m.get("size", 5))
                    elif was_ink and ov is not None:
                        ov.clear()  # leaving Screen ink wipes it, like PowerPoint's pen
                elif t == "m":
                    if mode["cursor"]:
                        a = m.get("a")
                        if a == "move":
                            mouse.move(float(m["dx"]), float(m["dy"]))
                        elif a == "click":
                            mouse.click(m.get("b", "left"))
                        elif a in ("down", "up"):
                            mouse.button(m.get("b", "left"), a == "down")
                        elif a == "scroll":
                            mouse.scroll(float(m.get("dx", 0)), float(m.get("dy", 0)))
                        elif a == "zoom":
                            mouse.zoom(int(m.get("steps", 0)))
                elif t == "t":
                    if mode["touch"]:
                        tdev = get_touch()
                        if tdev is not None:
                            for kind, bid, nx, ny in m["e"]:
                                x, y = cap.to_screen(nx, ny)
                                tdev.event(kind, int(bid), x, y)
                elif t == "k":
                    k = m.get("k")
                    if k == "undo" and mode["ink"] and ov is not None:
                        ov.undo()
                    elif k == "clear":
                        if ov is not None:
                            ov.clear()
                    else:
                        press_combo(k)
                        if k in ("prev", "next") and mode["ink"] and ov is not None and m.get("autoclear", True):
                            ov.clear()
        finally:
            streamer.cancel()
            pen.release()
            mouse.release()
            if touch_dev["t"] is not None:
                touch_dev["t"].release()
            if ov is not None:
                ov.clear()
            pool.shutdown(wait=False)
            print("[ws] tablet disconnected")
        return ws

    # ---- PC-side pairing page (only reachable from this PC) ----
    def local_only(request):
        return request.remote in ("127.0.0.1", "::1")

    async def setup_page(request):
        if not local_only(request):
            return web.Response(status=403)
        return web.Response(text=pairing.render_setup(state), content_type="text/html")

    async def setup_json(request):
        if not local_only(request):
            return web.Response(status=403)
        ws = active["ws"]
        return web.json_response({"version": state["version"], "connected": ws is not None and not ws.closed})

    async def on_startup(app):
        hs = state["hotspot"]
        print("  Starting hotspot…")
        await hs.start(args.hotspot)
        ip = hs.ip if hs.kind else lan_ip()
        state["url"] = f"http://{ip}:{args.port}/?token={args.token}"
        state["version"] += 1
        print_banner(args, cap, state)
        if not args.no_browser:
            webbrowser.open(f"http://localhost:{args.port}/setup")

    async def on_cleanup(app):
        if state.get("overlay") is not None:
            state["overlay"].close()
        await state["hotspot"].stop()

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/setup", setup_page)
    app.router.add_get("/setup.json", setup_json)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app, cap


def print_banner(args, cap, state):
    m, hs = cap.mon, state["hotspot"]
    print("\n  TabDraw is running")
    print(f"  Mirroring monitor {args.monitor}: {m['width']}x{m['height']}")
    print(f"  Hotspot: {hs.message}")
    print(f"  Firewall: {state['firewall']}")
    print(f"\n  Pair the tablet:  http://localhost:{args.port}/setup  (QR codes stay hidden until you click Show)")
    print(f"  USB instead:      adb reverse tcp:{args.port} tcp:{args.port}  (the link is on the pairing page)")
    print("\n  Press Ctrl+C to stop (this also turns the hotspot off).\n")


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser(description="Use a tablet + S Pen as a drawing display for this PC.")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--monitor", type=int, default=1, help="monitor to mirror (1 = primary)")
    ap.add_argument("--fps", type=int, default=60, help="max frames per second")
    ap.add_argument("--no-dxcam", action="store_true", help="use the simpler (slower) mss capture")
    ap.add_argument("--quality", type=int, default=75, help="JPEG quality 30-95")
    ap.add_argument("--max-width", type=int, default=1920, help="downscale frames wider than this")
    ap.add_argument("--token", default=None, help="access token (default: saved in tabdraw_config.json)")
    ap.add_argument("--hotspot", choices=["auto", "wifidirect", "mobile", "off"], default="auto",
                    help="private hotspot for the tablet (default auto: Wi-Fi Direct, else Mobile Hotspot)")
    ap.add_argument("--new-pairing", action="store_true", help="new Wi-Fi name, password and token")
    ap.add_argument("--no-browser", action="store_true", help="don't open the QR pairing page")
    ap.add_argument("--list-monitors", action="store_true")
    args = ap.parse_args()

    if args.list_monitors:
        with MSS() as sct:
            for i, m in enumerate(sct.monitors[1:], 1):
                print(f"{i}: {m['width']}x{m['height']} at ({m['left']},{m['top']})")
        return

    cfg = pairing.load_config(reset=args.new_pairing)
    args.token = args.token or cfg["token"]
    state = {
        "cfg": cfg,
        "hotspot": Hotspot(cfg["ssid"], cfg["password"]),
        "firewall": pairing.ensure_firewall(args.port),
        "url": "",
        "version": 0,
    }
    app, cap = build_app(args, state)
    web.run_app(app, host="0.0.0.0", port=args.port, print=None)


if __name__ == "__main__":
    main()
