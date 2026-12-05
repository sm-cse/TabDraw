"""
TabDraw launcher (run by start.bat).

- Turns off the console's QuickEdit mode, so clicking inside the window can't freeze
  TabDraw until Enter is pressed.
- Shows what's happening right away.
- Installs packages only when something is missing (first run), then starts the server.
"""
import importlib.util
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
IS_WIN = sys.platform == "win32"
FAST_MARKER = HERE / ".fast_capture_tried"

REQUIRED = ["aiohttp", "mss", "PIL", "segno", "psutil", "numpy"]
if IS_WIN:
    REQUIRED += ["winrt.windows.devices.wifidirect", "winrt.windows.networking.networkoperators",
                 "winrt.windows.networking.connectivity", "winrt.windows.security.credentials"]


def no_quickedit():
    if not IS_WIN:
        return
    import ctypes
    k32 = ctypes.windll.kernel32
    handle = k32.GetStdHandle(-10)  # STD_INPUT_HANDLE
    mode = ctypes.c_uint32()
    if k32.GetConsoleMode(handle, ctypes.byref(mode)):
        ENABLE_QUICK_EDIT_MODE, ENABLE_EXTENDED_FLAGS = 0x40, 0x80
        k32.SetConsoleMode(handle, (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS)


def missing(mods):
    out = []
    for m in mods:
        try:
            if importlib.util.find_spec(m) is None:
                out.append(m)
        except (ImportError, ValueError):
            out.append(m)
    return out


def pip(req_file):
    return subprocess.call([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                            "-r", str(HERE / req_file)])


def main():
    no_quickedit()
    print("\n  ==============================")
    print("   TabDraw is starting...")
    print("  ==============================\n", flush=True)

    need = missing(REQUIRED)
    if need:
        print("  Installing required packages (first run only, about a minute)...\n", flush=True)
        if pip("requirements.txt") != 0:
            print("\n  Could not install the required packages. Check the internet connection and try again.")
            return 1
        print()
    else:
        print("  Packages: OK", flush=True)

    if not FAST_MARKER.exists() and missing(["simplejpeg"]):
        print("  Installing optional fast capture (one time)...\n", flush=True)
        if pip("requirements-fast.txt") != 0:
            print("  Fast capture not installed; the standard one will be used.")
        FAST_MARKER.write_text("tried\n")
        print()

    print("  Starting the server and hotspot...\n", flush=True)
    return subprocess.call([sys.executable, "-u", str(HERE / "server.py"), *sys.argv[1:]])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
