"""
Screen ink overlay: a transparent, click-through, always-on-top window over one
monitor. In "Screen ink" mode the S Pen draws here instead of into an app, so you
can write over anything: Acrobat full screen (Beamer PDFs), browsers, videos.

Your keyboard and mouse keep going to the app underneath, so slide keys still work.
Runs Tk on its own thread; other threads talk to it through a queue.
"""
import queue
import sys
import threading
import time

IS_WIN = sys.platform == "win32"
KEY = "#010203"  # this colour becomes fully transparent


class Overlay:
    def __init__(self, mon):
        self.mon = mon
        self.q = queue.Queue()
        self.ok = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._run, name="overlay", daemon=True)
        self.thread.start()
        self.ok.wait(5)

    # ---------------- public API (any thread) ----------------
    def style(self, color, size):
        self.q.put(("style", color, size))

    def pen(self, kind, x, y, p, tool):
        """kind: d/m/u/l like the pen injector; x/y are screen pixels."""
        self.q.put(("pen", kind, x - self.mon["left"], y - self.mon["top"], p, tool))

    def set_pointer(self, on):
        """Show a hover pointer on the PC screen where the S Pen is."""
        self.q.put(("pointer", bool(on)))

    def undo(self):
        self.q.put(("undo",))

    def clear(self):
        self.q.put(("clear",))

    def close(self):
        self.q.put(("quit",))

    # ---------------- Tk thread ----------------
    def _run(self):
        try:
            import tkinter as tk
        except Exception as e:  # noqa: BLE001
            self.error = f"tkinter missing: {e}"
            self.ok.set()
            return
        try:
            m = self.mon
            root = tk.Tk()
            root.overrideredirect(True)
            root.geometry(f"{m['width']}x{m['height']}+{m['left']}+{m['top']}")
            root.configure(bg=KEY)
            root.attributes("-topmost", True)
            if IS_WIN:
                root.attributes("-transparentcolor", KEY)
            cv = tk.Canvas(root, bg=KEY, highlightthickness=0, bd=0,
                           width=m["width"], height=m["height"])
            cv.pack(fill="both", expand=True)
            root.update_idletasks()
            self.hwnd = self._make_click_through(root) if IS_WIN else None
        except Exception as e:  # noqa: BLE001
            self.error = f"overlay failed: {e}"
            self.ok.set()
            return

        self.root, self.cv = root, cv
        self.color, self.size = "#c00000", 5.0
        self.n = 0              # stroke counter
        self.strokes = []       # stroke tags, oldest first
        self.cur = None         # current stroke tag
        self.last = None
        self.erasing = False
        self.show_pointer = True
        self.contact = False
        self.last_seen = 0.0
        # hover pointer: outer white ring + inner dot (visible on dark and light slides)
        self.ring = cv.create_oval(0, 0, 0, 0, outline="#ffffff", width=2, state="hidden")
        self.ring2 = cv.create_oval(0, 0, 0, 0, outline="#000000", width=1, state="hidden")
        self.dot = cv.create_oval(0, 0, 0, 0, outline="", state="hidden")
        self.laser = cv.create_oval(0, 0, 0, 0, fill="#ff2020", outline="#ffffff", width=2, state="hidden")
        self.ok.set()
        root.after(4, self._pump)
        root.after(1000, self._keep_on_top)
        root.after(100, self._auto_hide)
        root.mainloop()
        # Free Tk objects on this thread; Tcl aborts if another thread frees them.
        self.root = self.cv = None
        del root, cv
        import gc
        gc.collect()

    def _make_click_through(self, root):
        import ctypes
        u32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20
        WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80, 0x8000000
        hwnd = u32.GetParent(root.winfo_id()) or root.winfo_id()
        u32.GetWindowLongW.restype = ctypes.c_long
        style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        u32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                           style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        return hwnd

    def _keep_on_top(self):
        # Acrobat / PowerPoint full screen can cover us; push back on top without stealing focus.
        if self.hwnd:
            import ctypes
            HWND_TOPMOST = -1
            SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
            ctypes.windll.user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                              SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
        self.root.after(1000, self._keep_on_top)

    def _auto_hide(self):
        # The tablet doesn't always say when the pen leaves; hide the pointer/laser
        # once no hover events have arrived for a moment.
        if not self.contact and time.monotonic() - self.last_seen > 0.35:
            self._hide_pointer()
            self.cv.itemconfigure(self.laser, state="hidden")
        self.root.after(100, self._auto_hide)

    def _pump(self):
        try:
            for _ in range(500):
                self._handle(self.q.get_nowait())
        except queue.Empty:
            pass
        except SystemExit:
            return
        self.root.after(4, self._pump)

    def _handle(self, cmd):
        cv = self.cv
        op = cmd[0]
        if op == "style":
            self.color, self.size = cmd[1], max(1.0, float(cmd[2]))
        elif op == "undo":
            if self.strokes:
                cv.delete(self.strokes.pop())
        elif op == "clear":
            cv.delete("ink")
            self._hide_pointer()
            self.strokes.clear()
        elif op == "pointer":
            self.show_pointer = cmd[1]
            if not self.show_pointer:
                self._hide_pointer()
        elif op == "quit":
            self.root.destroy()
            raise SystemExit
        elif op == "pen":
            _, kind, x, y, p, tool = cmd
            self.last_seen = time.monotonic()
            self._pointer(kind, x, y, tool)
            if tool.startswith("apps-"):
                return  # Apps mode: the app draws the ink; we only show the pointer
            if tool == "laser":
                self._laser(kind, x, y)
            elif tool == "eraser":
                cv.itemconfigure(self.laser, state="hidden")
                if kind == "d":
                    self.erasing = True
                elif kind in ("u", "l"):
                    self.erasing = False
                if self.erasing and kind in ("d", "m"):
                    self._erase(x, y)
            else:
                cv.itemconfigure(self.laser, state="hidden")
                self._ink(kind, x, y, p)

    def _ink(self, kind, x, y, p):
        cv = self.cv
        if kind == "d":
            self.n += 1
            self.cur = f"s{self.n}"
            self.strokes.append(self.cur)
            self.last = (x, y)
            r = self._width(p) / 2
            cv.create_oval(x - r, y - r, x + r, y + r, fill=self.color, outline="", tags=("ink", self.cur))
        elif kind == "m" and self.cur and self.last:
            w = self._width(p)
            cv.create_line(*self.last, x, y, fill=self.color, width=w, capstyle="round",
                           joinstyle="round", tags=("ink", self.cur))
            self.last = (x, y)
        elif kind in ("u", "l"):
            self.cur = self.last = None

    def _width(self, p):
        # Same curve as the tablet: light touch ~45 %, normal ~100 %, full press ~155 % of the size.
        return max(1.0, self.size * (0.45 + 1.1 * (p or 0.5)))

    def _erase(self, x, y):
        r = max(10, self.size * 3)
        hit = set()
        for item in self.cv.find_overlapping(x - r, y - r, x + r, y + r):
            for t in self.cv.gettags(item):
                if t.startswith("s"):
                    hit.add(t)
        for t in hit:
            self.cv.delete(t)
            if t in self.strokes:
                self.strokes.remove(t)

    # ---------------- hover pointer ----------------
    def _hide_pointer(self):
        for i in (self.ring, self.ring2, self.dot):
            self.cv.itemconfigure(i, state="hidden")

    def _pointer(self, kind, x, y, tool):
        if kind == "d":
            self.contact = True
        elif kind in ("u", "l"):
            self.contact = False
        # Hidden while touching (the ink is the feedback), when leaving, or for the laser.
        if not self.show_pointer or tool == "laser" or self.contact or kind == "l":
            self._hide_pointer()
            return
        cv = self.cv
        if tool.endswith("eraser"):
            r = max(10, self.size * 3) if tool == "eraser" else 9
            cv.coords(self.ring, x - r, y - r, x + r, y + r)
            cv.coords(self.ring2, x - r + 2, y - r + 2, x + r - 2, y + r - 2)
            cv.itemconfigure(self.ring, outline="#ffffff", state="normal")
            cv.itemconfigure(self.ring2, state="normal")
            cv.itemconfigure(self.dot, state="hidden")
        else:
            color = self.color if tool == "pen" else "#ff3b30"
            r = max(4, self.size / 2 + 2) if tool == "pen" else 5
            cv.coords(self.dot, x - r, y - r, x + r, y + r)
            cv.coords(self.ring, x - r - 2, y - r - 2, x + r + 2, y + r + 2)
            cv.itemconfigure(self.dot, fill=color, state="normal")
            cv.itemconfigure(self.ring, outline="#000000" if color.lower() == "#ffffff" else "#ffffff",
                             state="normal")
            cv.itemconfigure(self.ring2, state="hidden")
        for i in (self.ring, self.ring2, self.dot):
            cv.tag_raise(i)

    def _laser(self, kind, x, y):
        if kind == "l":
            self.cv.itemconfigure(self.laser, state="hidden")
            return
        r = 9
        self.cv.coords(self.laser, x - r, y - r, x + r, y + r)
        self.cv.itemconfigure(self.laser, state="normal")
        self.cv.tag_raise(self.laser)
