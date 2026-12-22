#!/usr/bin/env python3
"""
SondeR cat v2 — pixel cats that live on your desktop. Windows + Linux.

What's new in v2:
  * buttery-smooth animation (25 fps, time-based frames, sub-pixel movement)
  * fixed drag glitches (the cat now keeps up even with very fast drags)
  * fixed typing-reaction flicker (hysteresis on the kneading state)
  * MULTIPLE CATS — add as many as you like, each with its own color,
    pattern and size (right-click -> Cats -> Add a cat)
  * 10 fur colors + custom color picker + 5 patterns
  * cats remember where you left them

Everything else from v1: eye tracking, cursor hunting, kneading, overheat,
scroll paper play, naps, petting, mochi drag + wobble, startle, peek mode
during fullscreen video, stretch reminders, Pomodoro, AI-agent reactions.

Run:  python sondercat.py       Quit: right-click a cat -> Quit
"""

import json
import re
import math
import os
import platform
import random
import subprocess
import sys
import time
import traceback
from collections import deque

ERROR_LOG = os.path.join(os.path.expanduser("~"), "sondercat_error.log")


def _fatal(title, details):
    """Never fail silently: log the error and show a native dialog."""
    msg = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {title}\n{details}\n"
    try:
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(msg + "\n" + "-" * 60 + "\n")
    except Exception:
        pass
    shown = False
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0, f"{title}\n\n{details[-900:]}\n\n"
                   f"Full details saved to:\n{ERROR_LOG}",
                "SondeR cat couldn't start", 0x10)
            shown = True
        except Exception:
            pass
    if not shown:
        sys.stderr.write(msg)


# bundled-libraries mode: the Windows installer ships PySide6/pynput
# pre-extracted next to the app — no pip involved, ever
if platform.system() == "Windows":
    _here = os.path.dirname(os.path.abspath(__file__))
    for _cand in (os.path.join(_here, "libs"),
                  os.path.join(_here, "..", "libs")):
        _cand = os.path.abspath(_cand)
        if os.path.isdir(_cand) and _cand not in sys.path:
            sys.path.insert(0, _cand)
            break

LINUX_DEPS_HINT = (
    "  Debian/Ubuntu:  sudo apt install libxcb-cursor0 libgl1 "
    "libxkbcommon-x11-0 libegl1\n"
    "  Fedora:         sudo dnf install xcb-util-cursor libxkbcommon-x11\n"
    "  Arch:           sudo pacman -S xcb-util-cursor libxkbcommon-x11\n"
    "  openSUSE:       sudo zypper install libxcb-cursor0 libxkbcommon-x11-0\n"
    "  Alpine:         sudo apk add xcb-util-cursor mesa-gl libxkbcommon"
)


def _linux_platform_shim():
    """Make the cat behave the same everywhere:
    - pure X11: nothing to do (full features)
    - Wayland WITH XWayland: force Qt onto xcb so window positioning,
      always-on-top, and cursor tracking keep working
    - pure Wayland (no XWayland): run natively, warn about limits"""
    if platform.system() != "Linux":
        return None
    if os.environ.get("QT_QPA_PLATFORM"):
        return "user-set"
    wayland = (os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
               or bool(os.environ.get("WAYLAND_DISPLAY")))
    if wayland:
        if os.environ.get("DISPLAY"):
            os.environ["QT_QPA_PLATFORM"] = "xcb"     # XWayland bridge
            return "xwayland"
        return "wayland"
    return None


def _linux_preflight_warn():
    """Warn (never block) if display libraries Qt commonly needs look
    absent — the message lands above Qt's own error if startup fails."""
    if platform.system() != "Linux":
        return
    try:
        import ctypes.util
        if ctypes.util.find_library("c") is None:
            return                       # ldconfig unusable (e.g. musl)
        missing = [n for n in ("xcb-cursor", "xkbcommon-x11")
                   if ctypes.util.find_library(n) is None]
        if missing:
            sys.stderr.write(
                "[SondeR cat] Heads-up: system libraries possibly missing: "
                + ", ".join(missing) + "\nIf the window fails to open, "
                "install them:\n" + LINUX_DEPS_HINT + "\n")
    except Exception:
        pass


PLATFORM_NOTE = _linux_platform_shim()
_linux_preflight_warn()

try:
    from PySide6.QtCore import (Qt, QTimer, QObject, QPoint, QPointF, QRect,
                            QRectF, Signal)
    from PySide6.QtGui import (QAction, QColor, QCursor, QFont,
                               QGuiApplication, QIcon, QImage, QPainter,
                               QPainterPath, QPixmap, QFontMetrics, QPolygonF, QPen)
    from PySide6.QtWidgets import (QApplication, QColorDialog, QInputDialog,
                                   QLineEdit, QMenu, QMessageBox,
                                   QSystemTrayIcon, QVBoxLayout, QWidget)
except Exception:
    _fatal("PySide6 (the GUI library) isn't installed correctly.",
           "Fix: run install.bat again (Windows) or ./install.sh (Linux).\n"
           "On Linux, also make sure system display libraries exist:\n"
           + LINUX_DEPS_HINT + "\n\n" + traceback.format_exc())
    sys.exit(1)

try:
    import sprites
except Exception:
    _fatal("sprites.py is missing or broken.",
           "sondercat.py and sprites.py must be in the same folder.\n"
           "Re-extract the whole zip, then run the installer again.\n\n"
           + traceback.format_exc())
    sys.exit(1)

APP_NAME = "SondeR cat"
APP_VERSION = "10.0.2"
APP_BUILD = "1222a"

# Distribution channel. The GitHub build self-updates from the repo; the
# Microsoft Store build is packaged as MSIX (read-only, Microsoft handles
# updates), so its self-updater is disabled. The Store packaging step drops
# a "STORE_BUILD" marker file next to this script to flip the channel — the
# source file itself is identical in both builds.
def _detect_channel():
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if os.path.exists(os.path.join(here, "STORE_BUILD")):
            return "store"
        # MSIX apps install under ...\WindowsApps\... — treat as store too
        if "windowsapps" in here.replace("/", "\\").lower():
            return "store"
    except Exception:
        pass
    return "github"


APP_CHANNEL = _detect_channel()
IS_STORE_BUILD = (APP_CHANNEL == "store")
CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".sondercat.json")
# Ko-fi donation page (0% fees on donations). Replace "verisonder" with your
# Ko-fi username once your page is live: https://ko-fi.com/<username>
KOFI_URL = "https://ko-fi.com/verisonder"
AGENT_FILE = os.path.join(os.path.expanduser("~"), ".sondercat_agent")
PID_PATH = os.path.join(os.path.expanduser("~"), ".sondercat_pid")

TOP_MARGIN = 68
TICK_MS = 33                    # ~30 fps
WIGGLE_SENS = {"high": (3, 12), "medium": (4, 20), "low": (6, 30)}

CAT_DEFAULTS = {"palette": "orange tabby", "pattern": "tabby",
                "custom_body": None, "scale": 6, "pos": None}
GLOBAL_DEFAULTS = {"stretch_minutes": 50, "sleep_seconds": 180,
                   "auto_peek": False, "chase_enabled": True,
                   "name": "", "pinned": "", "reminders": [], "laser_only": True, "wiggle_hide": True,
                   "wiggle_sens": "medium",
                   "force_sleep": False, "watch_sprites": False,
                   "window_perch": True, "perch_freq": "instant",
                   "perch_nap_chance": 0.0,
                   "corner_stand": False, "corner_freq": "sometimes",
                   "auto_update": True,
                   "dance_music": True, "dance_on_sound": False,
                   "gemini_key": "", "screen_vision": False,
                   "vision_consent": False,
                   "guide_mode": False, "guide_consent": False,
                   "guide_quality": "fast",
                   "duck_high_score": 0, "sound_volume": 1.0,
                   "feeding": False, "food_level": 1.0, "water_level": 1.0,
                   "feed_last": 0, "bowl_pos": None, "bowl_hide_apps": False,
                   "guard_mode": False, "guard_timer_min": 0,
                   "hide_mode": False,
                   "art_style": "new", "gravity": True, "no_shorts": True}

(IDLE, KNEAD, SLEEP, CHASE, DRAG, STRETCH,
 OVERHEAT, SCROLLPLAY, PEEK, THINK, DANCE) = range(11)


# ----------------------------------------------------------------- config ----

def load_config():
    cfg = {"global": dict(GLOBAL_DEFAULTS), "cats": [dict(CAT_DEFAULTS)]}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if "cats" in raw:                                   # v2 format
            cfg["global"].update(raw.get("global", {}))
            cats = []
            for c in raw["cats"]:
                d = dict(CAT_DEFAULTS)
                d.update(c)
                cats.append(d)
            if cats:
                cfg["cats"] = cats
        else:                                               # migrate v1
            for k in GLOBAL_DEFAULTS:
                if k in raw:
                    cfg["global"][k] = raw[k]
            for k in CAT_DEFAULTS:
                if k in raw:
                    cfg["cats"][0][k] = raw[k]
    except Exception:
        pass
    # one-time: the cat stays awake on windows and no longer hides for
    # full-screen apps (both can still be switched back on in Settings)
    g = cfg["global"]
    if not g.get("_mig_awake_v1"):
        g["_mig_awake_v1"] = True
        g["perch_nap_chance"] = 0.0
        g["auto_peek"] = False
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


def claim_single_instance():
    """Make THIS process the one and only cat.

    We write our PID to a small file, then keep an eye on it. Whenever a newer
    cat launches it stamps the file with its own PID, so any older cat notices
    a PID that isn't its own and hard-exits — taking its threads, and crucially
    every audio device it ever opened, down with it.

    This is what closes the "music won't stop" hole for good. No in-process fix
    can silence a DIFFERENT process's soundtrack, so an orphaned cat left over
    from an earlier launch could keep the Duck Hunt music going forever no
    matter how many times you hit Esc in the cat you can see. Now the old one
    retires itself within a couple of seconds of the new one appearing.

    Deliberately no PID-killing: PIDs get recycled and we don't want to shoot
    an innocent process. The old cat stands down on its own.
    """
    import threading
    me = os.getpid()

    def _stamp():
        try:
            with open(PID_PATH, "w", encoding="utf-8") as f:
                f.write(str(me))
        except Exception:
            pass

    def _owner():
        try:
            with open(PID_PATH, "r", encoding="utf-8") as f:
                return int(f.read().strip() or 0)
        except Exception:
            return me            # missing/unreadable: assume we still own it

    _stamp()

    def _watch():
        while True:
            time.sleep(2.0)
            if _owner() != me:   # a newer cat took over — stand down, audio too
                os._exit(0)

    threading.Thread(target=_watch, daemon=True).start()


CMD_PATH = os.path.join(os.path.expanduser("~"), ".sondercat_cmd")


def _pid_alive(pid):
    try:
        if sys.platform == "win32":
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, int(pid))   # QUERY_LIMITED_INFO
            if not h:
                return False
            code = ctypes.c_ulong(0)
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259          # STILL_ACTIVE
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def _just_booted():
    """True right after login: an autostart launch shouldn't pop Settings."""
    try:
        if sys.platform == "win32":
            import ctypes
            ms = ctypes.windll.kernel32.GetTickCount64
            ms.restype = ctypes.c_ulonglong
            return ms() < 150000
        with open("/proc/uptime", "r") as f:
            return float(f.read().split()[0]) < 150
    except Exception:
        return False


def ask_running_cat_for_settings():
    """Clicking the shortcut while a cat is already running: ask THAT cat to
    open its Settings window instead of starting a second one. Returns True
    when the running cat answered (then this process just exits)."""
    try:
        with open(PID_PATH, "r", encoding="utf-8") as f:
            pid = int(f.read().strip() or 0)
    except Exception:
        return False
    me = os.getpid()
    if not pid or pid == me or not _pid_alive(pid):
        return False
    try:
        with open(CMD_PATH, "w", encoding="utf-8") as f:
            json.dump({"cmd": "settings", "t": time.time(), "pid": me}, f)
    except Exception:
        return False
    for _ in range(30):                     # the running cat checks twice a second
        time.sleep(0.1)
        try:
            with open(CMD_PATH, "r", encoding="utf-8") as f:
                if json.load(f).get("ack"):
                    return True
        except Exception:
            pass
    return False


def _flag_autostart_shortcut():
    """Windows: make the Startup-folder shortcut pass --autostart, so a
    login launch never pops the Settings window (only a click does)."""
    if sys.platform != "win32":
        return
    lnk = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows",
                       "Start Menu", "Programs", "Startup", "SondeR cat.lnk")
    if not os.path.exists(lnk):
        return
    ps = ("$w=New-Object -ComObject WScript.Shell;"
          f"$s=$w.CreateShortcut('{lnk}');"
          "if($s.Arguments -notmatch '--autostart'){"
          "$s.Arguments=$s.Arguments+' --autostart';$s.Save()}")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden",
                          "-Command", ps], creationflags=0x08000000)
    except Exception:
        pass


def custom_palette(body_hex):
    base = QColor(body_hex)
    return {
        "B": base.name(), "S": base.darker(140).name(), "W": "#f6f2e9",
        "K": base.darker(300).name(), "E": "#f8f8f4", "N": "#e06a7c",
        "M": base.darker(300).name(), "Z": "#eeb0a0", "P": "#2c5a34",
    }


# --------------------------------------------------- global input watchers ---

def dpr_of(raw):
    """Display scaling of the screen a physical-pixel rect sits on."""
    try:
        for scr in QGuiApplication.screens():
            d = scr.devicePixelRatio() or 1.0
            g = scr.geometry()
            cx, cy = (raw[0] + raw[2]) / 2 / d, (raw[1] + raw[3]) / 2 / d
            if g.contains(int(cx), int(cy)):
                return d
        return QGuiApplication.primaryScreen().devicePixelRatio() or 1.0
    except Exception:
        return 1.0


class WinCloser:
    """Finds open windows / active browser tabs that match the block list,
    and closes them (a window gets WM_CLOSE; a browser tab gets Ctrl+W, but
    only after its window is really in front)."""
    BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe",
                "opera.exe", "opera_gx.exe", "vivaldi.exe", "helium.exe",
                "arc.exe", "chromium.exe", "librewolf.exe", "waterfox.exe",
                "zen.exe", "floorp.exe", "thorium.exe"}

    def __init__(self):
        import ctypes
        from ctypes import wintypes as wt
        self.ct, self.wt = ctypes, wt
        u = self.u = ctypes.WinDLL("user32", use_last_error=True)
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.PROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        u.EnumWindows.argtypes = [self.PROC, wt.LPARAM]
        for f in ("IsWindowVisible", "IsIconic", "IsWindow",
                  "SetForegroundWindow", "BringWindowToTop"):
            getattr(u, f).argtypes = [wt.HWND]
            getattr(u, f).restype = wt.BOOL
        u.GetForegroundWindow.restype = wt.HWND
        u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
        u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
        u.GetWindowLongW.restype = ctypes.c_long
        k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k.OpenProcess.restype = wt.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [
            wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        k.CloseHandle.argtypes = [wt.HANDLE]
        k.GetCurrentThreadId.restype = wt.DWORD

    def title(self, hwnd):
        b = self.ct.create_unicode_buffer(512)
        self.u.GetWindowTextW(hwnd, b, 512)
        return b.value

    def exe(self, hwnd):
        pid = self.wt.DWORD(0)
        self.u.GetWindowThreadProcessId(hwnd, self.ct.byref(pid))
        if pid.value == os.getpid():
            return None, pid.value
        h = self.k.OpenProcess(0x1000, False, pid.value)
        if not h:
            return "", pid.value
        try:
            b = self.ct.create_unicode_buffer(520)
            n = self.wt.DWORD(520)
            if self.k.QueryFullProcessImageNameW(h, 0, b, self.ct.byref(n)):
                return os.path.basename(b.value).lower(), pid.value
            return "", pid.value
        finally:
            self.k.CloseHandle(h)

    def match(self, entries, hwnd):
        """('app'|'tab', entry) if this window is on the list, else None."""
        exe, _pid = self.exe(hwnd)
        if exe is None:
            return None                               # one of our own
        stem = exe[:-4] if exe.endswith(".exe") else exe
        title = self.title(hwnd).lower()
        for e in entries:
            if e.endswith(".exe"):
                if exe == e:
                    return "app", e
            elif e == stem:
                return "app", e
            elif e in title:
                return ("tab" if exe in self.BROWSERS else "app"), e
        return None

    def find(self, entries):
        """First visible, non-minimized top-level window on the list."""
        found = []
        u = self.u

        def cb(hwnd, _l):
            try:
                if (not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd)
                        or not self.title(hwnd)
                        or u.GetWindowLongW(hwnd, -20) & 0x00000080):
                    return True                       # hidden / tool window
                m = self.match(entries, hwnd)
                if m:
                    found.append((int(hwnd), m[0], m[1]))
                    return False
            except Exception:
                pass
            return True
        u.EnumWindows(self.PROC(cb), 0)
        return found[0] if found else None

    def any_app_open(self):
        """Is any real app window showing (not minimized, not the desktop,
        taskbar or one of the cat's own windows)?"""
        found = []
        u = self.u

        def cb(hwnd, _l):
            try:
                if (not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd)
                        or not self.title(hwnd)
                        or u.GetWindowLongW(hwnd, -20) & 0x00000080):
                    return True
                cls = self.ct.create_unicode_buffer(64)
                u.GetClassNameW(hwnd, cls, 64)
                if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd",
                                 "Shell_SecondaryTrayWnd"):
                    return True
                exe, _p = self.exe(hwnd)
                if exe is None or exe in ("textinputhost.exe",
                                          "applicationframehost.exe"):
                    return True                    # ours / invisible hosts
                r = self.rect_raw(hwnd)
                if r and (r[2] - r[0]) > 300 and (r[3] - r[1]) > 200:
                    found.append(hwnd)
                    return False
            except Exception:
                pass
            return True
        u.EnumWindows(self.PROC(cb), 0)
        return bool(found)

    def open_things(self):
        """What's open right now, for the block-list picker:
        [(label, entry)] — apps by exe name, browser windows by site."""
        seen, out = set(), []
        u = self.u

        def cb(hwnd, _l):
            try:
                if (not u.IsWindowVisible(hwnd) or not self.title(hwnd)
                        or u.GetWindowLongW(hwnd, -20) & 0x00000080):
                    return True
                exe, _p = self.exe(hwnd)
                if not exe or exe in ("explorer.exe", "textinputhost.exe",
                                      "applicationframehost.exe",
                                      "systemsettings.exe"):
                    return True
                title = self.title(hwnd)
                stem = exe[:-4] if exe.endswith(".exe") else exe
                if exe in self.BROWSERS:
                    parts = [p.strip() for p in title.split(" - ")]
                    site = parts[-2] if len(parts) >= 3 else parts[0]
                    site = re.sub(r"^\(\d+\)\s*", "", site)
                    if site and site.lower() not in seen:
                        seen.add(site.lower())
                        out.append((f"🌐 tab: {site}", site.lower()))
                elif stem not in seen:
                    seen.add(stem)
                    out.append((f"🪟 app: {stem}  ({title[:40]})", stem))
            except Exception:
                pass
            return True
        u.EnumWindows(self.PROC(cb), 0)
        return out

    def youtube_windows(self):
        """(hwnd, title) of visible browser windows showing YouTube."""
        out = []
        u = self.u

        def cb(hwnd, _l):
            try:
                if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
                    return True
                t = self.title(hwnd)
                if "youtube" in t.lower():
                    exe, _p = self.exe(hwnd)
                    if exe in self.BROWSERS:
                        out.append((int(hwnd), t))
            except Exception:
                pass
            return True
        u.EnumWindows(self.PROC(cb), 0)
        return out

    @staticmethod
    def browser_url(hwnd):
        """The address bar of a browser window, read through Windows UI
        Automation (a hidden PowerShell, ~1 s). '' if it can't be read."""
        ps = ("Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes;"
              "$A=[System.Windows.Automation.AutomationElement];"
              f"$e=$A::FromHandle([IntPtr]{int(hwnd)});"
              "$c=New-Object System.Windows.Automation.PropertyCondition("
              "$A::ControlTypeProperty,"
              "[System.Windows.Automation.ControlType]::Edit);"
              "$cd=New-Object System.Windows.Automation.PropertyCondition("
              "$A::ControlTypeProperty,"
              "[System.Windows.Automation.ControlType]::Document);"
              # the page itself carries its full address (the address bar
              # often hides the path, e.g. just 'youtube.com')
              "foreach($q in @($cd,$c)){"
              "$d=$e.FindFirst([System.Windows.Automation.TreeScope]::Descendants,$q);"
              "if($d){$p=$null;if($d.TryGetCurrentPattern("
              "[System.Windows.Automation.ValuePattern]::Pattern,[ref]$p)){"
              "$v=$p.Current.Value;if($v -match 'youtube'){$v;break}}}}")
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                                "-ExecutionPolicy", "Bypass", "-Command", ps],
                               capture_output=True, text=True, timeout=8,
                               creationflags=0x08000000)   # no console window
            return (r.stdout or "").strip()
        except Exception:
            return ""

    @staticmethod
    def taskbar_buttons():
        """[(name, x, y, w, h)] of the taskbar's app buttons, in physical
        pixels, read through UI Automation (hidden PowerShell, ~1 s)."""
        ps = ("Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes;"
              "$A=[System.Windows.Automation.AutomationElement];"
              "$cn=New-Object System.Windows.Automation.PropertyCondition("
              "$A::ClassNameProperty,'Shell_TrayWnd');"
              "$tb=$A::RootElement.FindFirst("
              "[System.Windows.Automation.TreeScope]::Children,$cn);"
              "if($tb){$bc=New-Object System.Windows.Automation.PropertyCondition("
              "$A::ControlTypeProperty,"
              "[System.Windows.Automation.ControlType]::Button);"
              "foreach($b in $tb.FindAll("
              "[System.Windows.Automation.TreeScope]::Descendants,$bc)){"
              "$r=$b.Current.BoundingRectangle;"
              "'{0}|{1}|{2}|{3}|{4}' -f $b.Current.Name,[int]$r.X,[int]$r.Y,"
              "[int]$r.Width,[int]$r.Height}}")
        out = []
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                                "-ExecutionPolicy", "Bypass", "-Command", ps],
                               capture_output=True, text=True, timeout=8,
                               creationflags=0x08000000)
            for line in (r.stdout or "").splitlines():
                parts = line.rsplit("|", 4)
                if len(parts) == 5:
                    try:
                        out.append((parts[0], *[int(v) for v in parts[1:]]))
                    except ValueError:
                        pass
        except Exception:
            pass
        return out

    NEVER_KILL = {"explorer.exe", "dwm.exe", "csrss.exe", "winlogon.exe",
                  "svchost.exe", "lsass.exe", "services.exe", "python.exe",
                  "pythonw.exe", "sondercat.exe", "taskmgr.exe",
                  "searchhost.exe", "startmenuexperiencehost.exe",
                  "shellexperiencehost.exe", "sihost.exe", "ctfmon.exe"}

    @classmethod
    def kill_exe(cls, exe):
        """Shut the whole app down (every process of that .exe)."""
        if not exe or exe.lower() in cls.NEVER_KILL:
            return False
        try:
            r = subprocess.run(["taskkill", "/F", "/T", "/IM", exe],
                               capture_output=True, text=True, timeout=8,
                               creationflags=0x08000000)
            return r.returncode == 0
        except Exception:
            return False

    @staticmethod
    def youtube_home_button(hwnd):
        """Screen rect (physical px) of YouTube's own "Home" entry in the
        left bar of this browser window, via UI Automation. None if not
        found."""
        ps = ("Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes;"
              "$A=[System.Windows.Automation.AutomationElement];"
              f"$e=$A::FromHandle([IntPtr]{int(hwnd)});"
              "$w=$e.Current.BoundingRectangle;"
              "$c=New-Object System.Windows.Automation.PropertyCondition("
              "$A::NameProperty,'Home');"
              "foreach($h in $e.FindAll("
              "[System.Windows.Automation.TreeScope]::Descendants,$c)){"
              "$r=$h.Current.BoundingRectangle;"
              "if($r.Width -gt 0 -and $r.X -lt $w.X+$w.Width*0.25 -and "
              "$r.Y -gt $w.Y+40){"
              "'{0}|{1}|{2}|{3}' -f [int]$r.X,[int]$r.Y,[int]$r.Width,"
              "[int]$r.Height;break}}")
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                                "-ExecutionPolicy", "Bypass", "-Command", ps],
                               capture_output=True, text=True, timeout=8,
                               creationflags=0x08000000)
            for line in (r.stdout or "").splitlines():
                parts = line.strip().split("|")
                if len(parts) == 4:
                    return tuple(int(v) for v in parts)
        except Exception:
            pass
        return None

    def bring_front(self, hwnd):
        u, k = self.u, self.k
        fg = u.GetForegroundWindow()
        t_fg = u.GetWindowThreadProcessId(fg, None) if fg else 0
        me = k.GetCurrentThreadId()
        if t_fg and t_fg != me:
            u.AttachThreadInput(me, t_fg, True)
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
        if t_fg and t_fg != me:
            u.AttachThreadInput(me, t_fg, False)

    def close(self, hwnd, kind):
        u = self.u
        if not u.IsWindow(hwnd):
            return False
        if kind == "app":
            # WM_CLOSE. Refused (returns 0) for apps running as admin
            return bool(u.PostMessageW(hwnd, 0x0010, 0, 0))
        # a tab: Ctrl+W, but ONLY into that browser window
        if int(u.GetForegroundWindow() or 0) != int(hwnd):
            return False
        if kind == "home_click":                   # press YouTube's Home button
            raw = self.rect_raw(hwnd)
            if raw is None:
                return False
            pt = self.wt.POINT()
            u.GetCursorPos(self.ct.byref(pt))
            hb = getattr(self, "home_rect", None)   # found by UI Automation
            if hb:
                u.SetCursorPos(hb[0] + hb[2] // 2, hb[1] + hb[3] // 2)
            else:
                u.SetCursorPos(raw[0] + int(self.home_dx * dpr_of(raw)),
                               raw[1] + int(self.home_dy * dpr_of(raw)))
            u.mouse_event(0x0002, 0, 0, 0, 0)      # left down
            u.mouse_event(0x0004, 0, 0, 0, 0)      # left up
            u.SetCursorPos(pt.x, pt.y)             # pointer goes right back
            return True
        if kind == "home":                         # leave for YouTube's home
            for vk, up in ((0x11, 0), (0x4C, 0), (0x4C, 2), (0x11, 2)):
                u.keybd_event(vk, 0, up, 0)        # Ctrl+L: address bar
            time.sleep(0.08)
            self.type_text("youtube.com")
            u.keybd_event(0x0D, 0, 0, 0)            # Enter
            u.keybd_event(0x0D, 0, 2, 0)
            return True
        for vk, up in ((0x11, 0), (0x57, 0), (0x57, 2), (0x11, 2)):
            u.keybd_event(vk, 0, up, 0)
        return True

    home_dx, home_dy = 37, 118                 # YouTube Home icon (logical px)

    def rect_raw(self, hwnd):
        r = self.wt.RECT()
        if not self.u.GetWindowRect(hwnd, self.ct.byref(r)):
            return None
        return (r.left, r.top, r.right, r.bottom)

    def type_text(self, text):
        """Type text into the focused box (Unicode key events)."""
        ct, wt = self.ct, self.wt

        class KEYBDINPUT(ct.Structure):
            _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD),
                        ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                        ("dwExtraInfo", ct.c_size_t)]

        class _U(ct.Union):
            _fields_ = [("ki", KEYBDINPUT), ("pad", ct.c_byte * 32)]

        class INPUT(ct.Structure):
            _fields_ = [("type", wt.DWORD), ("u", _U)]
        evs = []
        for ch in text:
            for fl in (0x0004, 0x0004 | 0x0002):     # UNICODE, then key-up
                i = INPUT(); i.type = 1
                i.u.ki = KEYBDINPUT(0, ord(ch), fl, 0, 0)
                evs.append(i)
        arr = (INPUT * len(evs))(*evs)
        self.u.SendInput(len(evs), arr, ct.sizeof(INPUT))


class WinScrollHook:
    """Low-level WH_MOUSE_LL wheel hook via ctypes with PROPER Win64 types
    (restype/argtypes declared — without them, pointer-sized values get
    truncated to 32-bit and the hook fails or crashes silently)."""

    def __init__(self, on_scroll):
        import threading
        self.on_scroll = on_scroll
        self.ok = False
        self.count = 0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def alive(self):
        return self._thread.is_alive()

    def _run(self):
        try:
            import ctypes
            from ctypes import wintypes as wt
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            WM_MOUSEWHEEL, WM_MOUSEHWHEEL, WH_MOUSE_LL = 0x020A, 0x020E, 14
            is64 = ctypes.sizeof(ctypes.c_void_p) == 8
            ULONG_PTR = ctypes.c_uint64 if is64 else ctypes.c_ulong
            LRESULT = ctypes.c_int64 if is64 else ctypes.c_long

            class MSLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD),
                            ("flags", wt.DWORD), ("time", wt.DWORD),
                            ("dwExtraInfo", ULONG_PTR)]

            HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int,
                                          wt.WPARAM, wt.LPARAM)
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC,
                                                 wt.HINSTANCE, wt.DWORD)
            user32.CallNextHookEx.restype = LRESULT
            user32.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int,
                                              wt.WPARAM, wt.LPARAM)
            user32.GetMessageW.restype = ctypes.c_int
            user32.GetMessageW.argtypes = (ctypes.POINTER(wt.MSG), wt.HWND,
                                           wt.UINT, wt.UINT)
            user32.TranslateMessage.argtypes = (ctypes.POINTER(wt.MSG),)
            user32.DispatchMessageW.restype = LRESULT
            user32.DispatchMessageW.argtypes = (ctypes.POINTER(wt.MSG),)
            kernel32.GetModuleHandleW.restype = wt.HMODULE
            kernel32.GetModuleHandleW.argtypes = (wt.LPCWSTR,)

            def proc(nCode, wParam, lParam):
                if nCode >= 0 and wParam in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
                    try:
                        ms = ctypes.cast(
                            lParam,
                            ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        delta = ctypes.c_short(
                            (ms.mouseData >> 16) & 0xFFFF).value / 120.0
                        self.count += 1
                        self.on_scroll(abs(delta) or 1.0)
                    except Exception:
                        pass
                return user32.CallNextHookEx(None, nCode, wParam, lParam)

            self._proc_ref = HOOKPROC(proc)          # must stay referenced
            hmod = kernel32.GetModuleHandleW(None)
            hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._proc_ref,
                                            hmod, 0)
            if not hook:
                return
            self.ok = True
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            self.ok = False


class InputWatcher:
    """Global keyboard + scroll watcher via pynput (shared by all cats).
    Degrades gracefully (e.g. Wayland): cats just won't react to typing."""

    def __init__(self, on_event=None):
        self.on_event = on_event
        self.last_key = 0.0
        self.last_any_key = 0.0     # ANY key incl. modifiers (phantom check)
        self.key_count = 0            # increments per real keypress
        self.key_times = deque(maxlen=80)
        self._MODS = {"ctrl", "ctrl_l", "ctrl_r", "shift", "shift_l",
                      "shift_r", "alt", "alt_l", "alt_r", "alt_gr",
                      "cmd", "cmd_l", "cmd_r"}
        # keys that should NOT make the cat "type along" — modifiers and
        # navigation/function keys. Space, backspace, enter, delete, arrows
        # etc. are NOT here, so they still count as writing.
        self._NO_TYPE_KEYS = self._MODS | {
            "tab", "esc", "caps_lock", "num_lock", "scroll_lock",
            "cmd", "cmd_l", "cmd_r",                     # Win key
            "menu", "print_screen", "pause", "insert",
            "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9",
            "f10", "f11", "f12", "f13", "f14", "f15", "f16", "f17",
            "f18", "f19", "f20",
        }
        self.last_scroll = 0.0
        self.scroll_accum = 0.0
        self.last_click = 0.0         # any mouse button, anywhere
        self.click_held = False
        self.key_zone = "km"          # left / middle / right of the keyboard
        self.kb_ok = self.mouse_ok = False
        self._down = set()
        try:
            from pynput import keyboard
            self._kb = keyboard.Listener(on_press=self._on_press,
                                             on_release=self._on_release)
            self._kb.daemon = True
            self._kb.start()
            self.kb_ok = True
        except Exception:
            pass
        self.pyn_count = 0
        self.on_ask = None
        self.on_esc = None
        self.on_update = None
        self.on_restart = None
        self._native = None
        if platform.system() == "Windows":
            try:
                self._native = WinScrollHook(self._native_scroll)
            except Exception:
                self._native = None
        self._touchpad = None            # two-finger touchpad detection: off
        # pynput runs AS WELL — belt and braces (double counts are harmless)
        self._ms = None
        try:
            from pynput import mouse
            self._ms = mouse.Listener(on_scroll=self._on_scroll,
                                      on_click=self._on_click)
            self._ms.daemon = True
            self._ms.start()
        except Exception:
            self._ms = None
        self.mouse_ok = bool(self._native or self._ms)

    def _on_release(self, key):
        try:
            self._down.discard(key)
            if hasattr(self, "_typed_down"):
                self._typed_down.discard(key)
        except Exception:
            pass

    def _on_press(self, key):
        # --- global shortcuts FIRST, before any filtering, so nothing can
        # block them (Ctrl+Space ask, Ctrl+Shift+Alt+P update / +R restart) ---
        try:
            self.last_any_key = time.time()   # modifiers count here — keeps
                                              # the phantom-purge honest
            self._down.add(key)
            if len(self._down) > 24:
                self._down.clear()
            names = {getattr(k, "name", None) for k in self._down}
            kn = getattr(key, "name", None)
            ch = getattr(key, "char", None)
            vk = getattr(key, "vk", None)
            if kn == "space" and self.on_ask is not None \
                    and (names & {"ctrl", "ctrl_l", "ctrl_r"}):
                self.on_ask()
            elif kn == "esc" and self.on_esc is not None:
                self.on_esc()
            has_ctrl = bool(names & {"ctrl", "ctrl_l", "ctrl_r"})
            has_shift = bool(names & {"shift", "shift_l", "shift_r"})
            has_alt = bool(names & {"alt", "alt_l", "alt_r", "alt_gr"})
            if has_ctrl and has_shift and has_alt:
                is_p = (vk == 0x50
                        or (isinstance(ch, str) and ch.lower() == "p")
                        or ch == "\x10")
                is_r = (vk == 0x52
                        or (isinstance(ch, str) and ch.lower() == "r")
                        or ch == "\x12")
                if is_p and self.on_update is not None:
                    self.on_update()
                if is_r and self.on_restart is not None:
                    self.on_restart()
        except Exception:
            pass

        # --- typing reaction (skip modifier/nav keys, handle auto-repeat) ---
        try:
            if getattr(key, "name", None) in self._NO_TYPE_KEYS:
                return                       # don't count AND don't refresh
        except Exception:
            pass
        now = time.time()
        if key in getattr(self, "_typed_down", set()):
            self.last_key = now              # held real key: keep pose, no count
            return
        try:
            if not hasattr(self, "_typed_down"):
                self._typed_down = set()
            self._typed_down.add(key)
            if len(self._typed_down) > 24:
                self._typed_down.clear()
        except Exception:
            pass
        self.last_key = now
        self.key_zone = self._zone_of(key)
        self.key_count += 1          # drives the typing-paw alternation
        self.key_times.append(now)
        if self.on_event:
            try:
                self.on_event()
            except Exception:
                pass

    _ZONE_L = set("`1234qwerasdfzxcv")
    _ZONE_R = set("90-=iop[]\\kl;'#,./")
    _ZONE_R_NAMES = {"enter", "backspace", "delete", "up", "down", "left",
                     "right", "home", "end", "page_up", "page_down"}

    def _zone_of(self, key):
        """Which end of the cat's keyboard a key is on (QWERTY layout)."""
        try:
            ch = getattr(key, "char", None)
            if isinstance(ch, str) and ch:
                c = ch.lower()
                # (the art's "left"/"right" paw frames are swapped vs. the
                # keyboard, so left keys use the kr frame and vice versa)
                if c in self._ZONE_L:
                    return "kr"
                if c in self._ZONE_R:
                    return "kl"
                return "km"
            if getattr(key, "name", None) in self._ZONE_R_NAMES:
                return "kl"
        except Exception:
            pass
        return "km"

    def _on_click(self, _x, _y, _button, pressed):
        self.click_held = bool(pressed)
        if pressed:
            self.last_click = time.time()

    def _native_scroll(self, amount):
        self.last_scroll = time.time()
        self.scroll_accum = min(self.scroll_accum + abs(amount) * 6, 60)
        if self.on_event:
            try:
                self.on_event()
            except Exception:
                pass

    def _on_scroll(self, _x, _y, dx, dy):
        amt = abs(dy) if dy else abs(dx)
        if not amt:
            return
        self.pyn_count += 1
        self.last_scroll = time.time()
        self.scroll_accum = min(self.scroll_accum + amt * 6, 60)
        if self.on_event:
            try:
                self.on_event()
            except Exception:
                pass

    def key_held(self):
        """True while a non-modifier key is genuinely held down. Guarded by
        recent key activity so a MISSED release (stale _down entry) can't
        freeze the paw forever: a real hold produces OS auto-repeat, which
        keeps last_key fresh."""
        if time.time() - max(self.last_key,
                             getattr(self, "last_any_key", 0.0)) > 1.2:
            # no key events AT ALL lately -> _down entries are phantoms.
            # (uses last_any_key, which modifiers DO refresh, so holding
            # Ctrl/Shift/Alt for a shortcut never gets purged mid-combo)
            if self._down:
                self._down.clear()
            return False
        try:
            for k in self._down:
                if getattr(k, "name", None) not in self._NO_TYPE_KEYS:
                    return True
        except Exception:
            pass
        return False

    def typing(self, window):
        return (time.time() - self.last_key) < window

    def keys_per_sec(self, window=4.0):
        now = time.time()
        return sum(1 for t in self.key_times if now - t < window) / window

    def scrolling(self, window=1.2):
        return (time.time() - self.last_scroll) < window

    def ensure_alive(self):
        """pynput listener threads can die silently — resurrect them."""
        try:
            if self.kb_ok and (self._kb is None or not self._kb.is_alive()):
                from pynput import keyboard
                self._kb = keyboard.Listener(on_press=self._on_press,
                                             on_release=self._on_release)
                self._kb.daemon = True
                self._kb.start()
        except Exception:
            pass
        try:
            if self._native is not None and not self._native.alive():
                self._native = WinScrollHook(self._native_scroll)
        except Exception:
            pass
        try:
            if self._ms is not None and not self._ms.is_alive():
                from pynput import mouse
                self._ms = mouse.Listener(on_scroll=self._on_scroll,
                                      on_click=self._on_click)
                self._ms.daemon = True
                self._ms.start()
        except Exception:
            pass


class FullscreenDetector:
    """Best-effort 'is the foreground window fullscreen?'."""

    def __init__(self):
        self.system = platform.system()
        self._x_display = None

    def check(self):
        try:
            if self.system == "Windows":
                return self._check_windows()
            if self.system == "Linux":
                return self._check_x11()
        except Exception:
            pass
        return False

    def _check_windows(self):
        import ctypes
        import ctypes.wintypes as wt
        u = ctypes.windll.user32
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return False
        cls = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(hwnd, cls, 64)
        if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
            return False
        # never count our OWN windows (the cat, the full-screen guard-beam
        # overlay, the ask box…) as "fullscreen video" — that would make the
        # cat hide from itself
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == os.getpid():
            return False
        rect = wt.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(rect))

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT),
                        ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]

        mon = u.MonitorFromWindow(hwnd, 2)
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        u.GetMonitorInfoW(mon, ctypes.byref(mi))
        m = mi.rcMonitor
        rect_fs = (rect.left <= m.left and rect.top <= m.top
                   and rect.right >= m.right and rect.bottom >= m.bottom)
        if not rect_fs:
            return False
        # belt + suspenders: ask Windows itself. SHQueryUserNotificationState
        # reports BUSY / D3D_FULL_SCREEN / PRESENTATION only for genuinely
        # fullscreen apps — a maximized/borderless window that merely covers
        # the monitor doesn't set these, which was causing phantom hides.
        try:
            state = ctypes.c_int(0)
            if ctypes.windll.shell32.SHQueryUserNotificationState(
                    ctypes.byref(state)) == 0:      # S_OK
                return state.value in (2, 3, 4)     # BUSY / D3D FS / PRESENT
        except Exception:
            pass
        return True                                  # API unavailable: rect only

    def _check_x11(self):
        if os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland" \
                and not os.environ.get("DISPLAY"):
            return False
        from Xlib import display, X
        if self._x_display is None:
            self._x_display = display.Display()
        d = self._x_display
        root = d.screen().root
        active = root.get_full_property(
            d.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
        if not active or not active.value:
            return False
        win = d.create_resource_object("window", active.value[0])
        state = win.get_full_property(d.intern_atom("_NET_WM_STATE"), 4)
        fs = d.intern_atom("_NET_WM_STATE_FULLSCREEN")
        return bool(state and fs in state.value)


def read_agent_status():
    try:
        with open(AGENT_FILE, "r", encoding="utf-8") as f:
            raw = f.read().strip()
        if raw:
            parts = raw.split("|", 1)
            kind = parts[0].strip().lower()
            label = parts[1].strip() if len(parts) > 1 else "Agent"
            if kind in ("working", "done"):
                return kind, label or "Agent"
    except Exception:
        pass
    return None, ""


def clear_agent_status():
    try:
        with open(AGENT_FILE, "w", encoding="utf-8") as f:
            f.write("")
    except Exception:
        pass


# ------------------------------------------------- live sprite reloading -----

SPRITE_CHARS = set(".KBSWENMZHGgO")
REQUIRED_FRAMES = ["sit_a", "sit_b", "blink", "type_a", "type_b",
                   "knead_a", "knead_b", "sleep", "run_a", "run_b",
                   "stretch", "dangle", "peek"]


def validate_sprites(ns):
    """Return (ok, message). Checks a freshly-executed sprites namespace so a
    bad edit can NEVER crash the app — worst case is a precise error."""
    try:
        W, H = int(ns["GRID_W"]), int(ns["GRID_H"])
        frames = ns["FRAMES"]
        for name in REQUIRED_FRAMES:
            if name not in frames:
                return False, f"Missing frame: {name.upper()}"
            g = frames[name]
            if len(g) != H:
                return False, (f"{name.upper()}: has {len(g)} rows, "
                               f"needs {H}")
            for i, row in enumerate(g):
                if len(row) != W:
                    return False, (f"{name.upper()}, row {i}: has "
                                   f"{len(row)} characters, needs {W}")
                bad = set(row) - SPRITE_CHARS
                if bad:
                    return False, (f"{name.upper()}, row {i}: illegal "
                                   f"character {sorted(bad)[0]!r}")
        ew, eh = int(ns["EYE_W"]), int(ns["EYE_H"])
        for name, cells in ns["EYE_CELLS"].items():
            if name not in frames:
                return False, f"EYE_CELLS points at unknown frame: {name}"
            g = frames[name]
            for (x, y) in cells:
                if not (0 <= x <= W - ew and 0 <= y <= H - eh):
                    return False, (f"EYE_CELLS for {name.upper()}: "
                                   f"({x},{y}) is outside the grid")
                blk = {g[y + yy][x + xx]
                       for yy in range(eh) for xx in range(ew)}
                if blk - {"E", "B", "K"}:
                    return False, (f"EYE_CELLS for {name.upper()}: "
                                   f"({x},{y}) isn't on an eye (E block)")
        for pname, pal in ns["PALETTES"].items():
            for key in "BSWKENMZP":
                if key not in pal:
                    return False, (f"Palette '{pname}' is missing "
                                   f"color {key!r}")
        for fn in ("apply_pattern", "add_halo", "render_frame",
                   "render_icon"):
            if not callable(ns.get(fn)):
                return False, f"Function {fn}() is missing"
        # dry-run one render to be extra safe
        img = ns["render_frame"](frames["sit_a"],
                                 ns["PALETTES"]["orange tabby"], 2)
        if img.width() != W * 2:
            return False, "render_frame produced a wrong-sized image"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    return True, "ok"


def reload_sprites():
    """Re-read sprites.py from disk; swap it in only if fully valid."""
    path = os.path.abspath(sprites.__file__)
    try:
        src = open(path, encoding="utf-8").read()
    except Exception as e:
        return False, f"Couldn't read sprites.py: {e}"
    ns = {"__file__": path, "__name__": "sprites"}
    try:
        exec(compile(src, path, "exec"), ns)
    except SyntaxError as e:
        return False, f"Syntax error at line {e.lineno}: {e.msg}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    ok, msg = validate_sprites(ns)
    if not ok:
        return False, msg
    for k, v in ns.items():
        if not k.startswith("__"):
            setattr(sprites, k, v)
    return True, "ok"


# ------------------------------------------------------------------ meow -----

class Meow:
    def __init__(self):
        self.fx = None
        self.wav = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "meow.wav")
        self.use_winsound = (platform.system() == "Windows"
                             and os.path.exists(self.wav))
        if self.use_winsound:
            return
        try:
            from PySide6.QtMultimedia import QSoundEffect
            from PySide6.QtCore import QUrl
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "meow.wav")
            if os.path.exists(path):
                self.fx = QSoundEffect()
                self.fx.setSource(QUrl.fromLocalFile(path))
                self.fx.setVolume(0.5)
        except Exception:
            self.fx = None

    def play(self):
        try:
            if self.use_winsound:
                import winsound
                winsound.PlaySound(self.wav,
                                   winsound.SND_FILENAME
                                   | winsound.SND_ASYNC
                                   | winsound.SND_NODEFAULT)
            elif self.fx:
                self.fx.play()
        except Exception:
            pass


# ------------------------------------------------------------- sound fx -----

def _sounds_enabled(g):
    """Sound is on whenever the volume slider is above zero. There is no
    separate on/off toggle anymore -- the slider sitting at 0 IS 'off'."""
    return g.get("sound_volume", 1.0) > 0


class SoundFX:
    """Procedural 8-bit sound effects + music for the cat and minigames.
    Everything is synthesized at runtime into WAV files (square waves and
    shaped noise) — nothing copyrighted, no audio files shipped.

    Windows playback uses the built-in winmm MCI API via ctypes (the bundled
    PySide6 is Essentials-only, so QtMultimedia does NOT exist there). MCI
    can play several sounds at once — music keeps looping while shots play.
    Non-Windows falls back to QtMultimedia's QSoundEffect if available."""

    SR = 22050

    def __init__(self, volume=1.0):
        import threading
        self._ok = False
        self._is_win = (platform.system() == "Windows")
        self._fx = {}                # non-Windows QSoundEffect cache
        self._open_aliases = set()   # MCI aliases opened
        self._music_on = False
        self._volume = max(0.0, min(1.0, volume))
        # Windows device-type fallback: mpegvideo (legacy DirectShow MCI) is
        # gone/broken on many Windows 11 machines, so we fall back to
        # waveaudio (pure waveOut). _pref_dev caches whichever type opened so
        # we don't re-probe on every play. waveaudio has no native looping,
        # so looping aliases are re-triggered by a small watcher thread.
        self._dev = {}               # alias -> device type that opened it
        self._pref_dev = None        # first device type known to work here
        self._loop_aliases = set()   # aliases that should keep looping
        self._mci_lock = threading.Lock()
        self._loop_lock = threading.Lock()
        self._loop_thread = None
        self._cmd_q = None           # background playback queue (lazy)
        self._worker = None          # background playback thread
        self._dead = False           # set on shutdown() so threads exit
        try:
            self._paths = {}
            self._build()
            self._ok = True
        except Exception:
            self._ok = False

    # ---- synthesis -------------------------------------------------------
    def _sq(self, freq, ms, vol=0.28, duty=0.5):
        n = int(self.SR * ms / 1000.0)
        if freq <= 0:
            return [0] * n
        # Build one period, then tile it (C-speed) instead of computing every
        # sample in Python — the longer tune would otherwise take ~1s to synth
        # and hitch the first sound. Rounding the period to an int shifts pitch
        # by only a few cents, which is inaudible.
        iperiod = max(2, int(round(self.SR / freq)))
        hi = int(vol * 32767)
        cut = int(iperiod * duty)
        one = [hi if k < cut else -hi for k in range(iperiod)]
        out = (one * (n // iperiod + 1))[:n]
        # short attack/release fade on the ends to avoid clicks
        e = min(80, n // 2)
        for i in range(e):
            f = i / 80.0
            out[i] = int(out[i] * f)
            out[n - 1 - i] = int(out[n - 1 - i] * f)
        return out

    def _wav(self, samples, name):
        import wave, struct, tempfile
        path = os.path.join(tempfile.gettempdir(), name)
        w = wave.open(path, "w")
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(self.SR)
        clip = lambda v: max(-32767, min(32767, int(v)))
        w.writeframes(b"".join(struct.pack("<h", clip(s)) for s in samples))
        w.close()
        return path

    def _build(self):
        import math, random
        # --- looping game music: a longer multi-phrase 8-bit tune so it
        #     doesn't loop every few seconds and grate. Square-wave lead over
        #     a steady square bass, all in A minor, arranged from four
        #     distinct phrases so a full pass runs ~36s before repeating. ---
        beat = 140
        A3, C4, D4, E4, F4, G4, A4, B4, C5, D5, E5 = (
            220, 262, 294, 330, 349, 392, 440, 494, 523, 587, 659)
        R = 0                                    # rest
        pA = [A4, E4, A4, C5, B4, G4, E4, G4,
              A4, E4, A4, C5, E5, C5, B4, A4]    # main hook
        pB = [D5, C5, B4, A4, G4, A4, B4, C5,
              D4, E4, F4, G4, A4, G4, E4, D4]    # answer, sweeps down then up
        pC = [A3, C4, E4, A4, G4, E4, C4, E4,
              D4, F4, A4, C5, B4, A4, G4, E4]    # bridge, opens up from low
        pD = [E4, G4, C5, E5, D5, C5, B4, G4,
              A4, C5, E5, A4, C5, B4, A4, R]     # climb, then a breath
        arrangement = [pA, pB, pA, pC,
                       pA, pB, pD, pC,
                       pA, pB, pA, pD,
                       pC, pB, pD, pA]           # ~36s, ends on pA (loops back)
        riff = [n for phrase in arrangement for n in phrase]
        # steady low-square bass groove, one loop per 16-note phrase (Am-F-G-Am)
        A2, E2, F2, G2 = 110, 82, 87, 98
        bass = [A2, R, A2, R, F2, R, A2, R,
                G2, R, G2, R, A2, R, E2, R]
        music = []
        for i, f in enumerate(riff):
            lead = self._sq(f, beat, vol=0.20)
            b = self._sq(bass[i % len(bass)], beat, vol=0.15, duty=0.25)
            music.extend(lead[j] + (b[j] if j < len(b) else 0)
                         for j in range(len(lead)))
        # Seamless loop: crossfade the tail into the head so you can't hear the
        # repeat. The loop boundary then falls on originally-adjacent samples,
        # so there's no click and no silent gap at the seam. (The tune starts
        # and ends on A4, so the blend is between the same note — very smooth.)
        xf = min(int(self.SR * 0.28), len(music) // 3)
        if xf > 0:
            tail, head = music[-xf:], music[:xf]
            blended = [int(tail[k] * (1.0 - k / xf) + head[k] * (k / xf))
                       for k in range(xf)]
            music = blended + music[xf:-xf]
        self._paths["music"] = self._wav(music, "sonder_music.wav")
        # --- pew: descending square laser + noise crackle ---
        pew = []
        n = int(self.SR * 0.13)
        for i in range(n):
            t = i / n
            period = self.SR / (1400 - 1050 * t)
            s = 0.30 if (i % period) / period < 0.5 else -0.30
            pew.append(int(s * ((1 - t) ** 1.5) * 32767))
        for i in range(int(self.SR * 0.04)):                # crackle tail
            env = 1 - i / (self.SR * 0.04)
            pew.append(int(random.uniform(-1, 1) * 0.18 * env * 32767))
        self._paths["shot"] = self._wav(pew, "sonder_shot.wav")
        # --- purr: REAL recorded cat purrs (royalty-free), shipped in
        # sounds/. Two variants: one for petting, one for sleeping.
        # If the sounds/ folder didn't reach this install (e.g. an update
        # that dropped the subfolder), the files are re-fetched from the
        # repo in the BACKGROUND so purr heals itself instead of staying
        # silently dead while the synth game sounds still work. ---
        snd_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "sounds")
        missing = []
        for key, fname in (("purr", "purr_pet.wav"),
                           ("purr_sleep", "purr_sleep.wav")):
            p = os.path.join(snd_dir, fname)
            if os.path.exists(p) and os.path.getsize(p) > 0:
                self._paths[key] = p
            else:
                missing.append((key, fname, p))
        if missing:
            import threading
            threading.Thread(target=self._heal_sounds,
                             args=(missing,), daemon=True).start()
        # --- bloop: duck hit — quick falling thunk ---
        bl = []
        n = int(self.SR * 0.16)
        for i in range(n):
            t = i / n
            period = self.SR / (620 - 420 * t)
            s = 0.32 if (i % period) / period < 0.5 else -0.32
            bl.append(int(s * (1 - t) * 32767))
        self._paths["hit"] = self._wav(bl, "sonder_hit.wav")

    def _heal_sounds(self, missing):
        """Re-download purr WAVs that didn't ship with this install. Runs on
        a daemon thread so a slow or absent network never blocks the UI; the
        moment a file lands its path is registered and purr starts working
        (the next petting/sleep purr will find it)."""
        import urllib.request
        base = ("https://raw.githubusercontent.com/"
                "Verisonder/SondeR-Cat/main/sounds/")
        for key, fname, dest in missing:
            try:
                req = urllib.request.Request(
                    base + fname, headers={"User-Agent": "SondeRcat"})
                with urllib.request.urlopen(req, timeout=25) as r:
                    data = r.read()
                if not data:
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as f:
                    f.write(data)
                self._paths[key] = dest
            except Exception:
                pass

    # ---- Windows MCI backend (built into winmm.dll, plays concurrently) --
    def _mci(self, cmd):
        import ctypes
        buf = ctypes.create_unicode_buffer(255)
        with self._mci_lock:
            ctypes.windll.winmm.mciSendStringW(cmd, buf, 254, 0)
        return buf.value

    def _mci_rc(self, cmd):
        """Like _mci but returns (return_code, value) atomically. rc==0 means
        the command succeeded — used to tell whether an 'open' actually took."""
        import ctypes
        buf = ctypes.create_unicode_buffer(255)
        with self._mci_lock:
            rc = ctypes.windll.winmm.mciSendStringW(cmd, buf, 254, 0)
        return rc, buf.value

    def _mci_reopen(self, key):
        """Close then reopen the alias so MCI binds to whatever output
        device is CURRENT (default) right now — this is how switching
        between speakers and earphones mid-session is picked up.

        Tries mpegvideo first (Win10 path, native looping), then waveaudio
        (Windows 11 fallback), then a typeless open as a last resort. The
        first type that works is cached in _pref_dev so later plays don't
        re-probe. Returns the alias, or None if nothing could open."""
        alias = f"sonder_{key}"
        if alias in self._open_aliases:
            self._mci(f"close {alias}")
            self._open_aliases.discard(alias)
        path = self._paths[key]
        order = ["mpegvideo", "waveaudio"]
        if self._pref_dev in order:
            order = [self._pref_dev] + [d for d in order
                                        if d != self._pref_dev]
        dev = None
        for cand in order:
            rc, _ = self._mci_rc(
                f'open "{path}" type {cand} alias {alias}')
            if rc == 0:
                dev = cand
                break
        if dev is None:                       # last resort: let MCI choose
            rc, _ = self._mci_rc(f'open "{path}" alias {alias}')
            if rc == 0:
                dev = "auto"
        if dev is None:
            return None
        if dev != "auto":
            self._pref_dev = dev
        self._dev[alias] = dev
        self._open_aliases.add(alias)
        # apply the current volume (MCI scale is 0..1000). waveaudio may not
        # honor this — harmless, it just ignores an unsupported command.
        vol = int(max(0.0, min(1.0, self._volume)) * 1000)
        self._mci(f"setaudio {alias} volume to {vol}")
        return alias

    def _ensure_loop_watcher(self):
        """Start the loop watcher thread once; it re-triggers waveaudio
        aliases that have finished (waveaudio can't 'play ... repeat')."""
        import threading
        if self._loop_thread is not None and self._loop_thread.is_alive():
            return
        self._loop_thread = threading.Thread(
            target=self._loop_watch, daemon=True)
        self._loop_thread.start()

    def _loop_watch(self):
        while True:
            time.sleep(0.15)
            if self._dead:
                break                          # engine shut down — exit thread
            with self._loop_lock:
                aliases = list(self._loop_aliases)
            for alias in aliases:
                try:
                    mode = self._mci(f"status {alias} mode")
                    if mode and mode.strip().lower() != "playing":
                        # re-check under the lock right before replay: if _stop
                        # just removed this alias (e.g. the user pressed Esc),
                        # or music was switched off, do NOT restart it — else
                        # the soundtrack keeps looping after the game ends.
                        with self._loop_lock:
                            if (alias in self._loop_aliases
                                    and not (alias == "sonder_music"
                                             and not self._music_on)):
                                self._mci(f"play {alias} from 0")
                except Exception:
                    pass

    def _play(self, key, loop=False):
        if not self._ok:
            return
        if self._is_win:
            # Opening/reopening an MCI device is slow; doing it inline froze
            # the UI for a beat on every shot. Hand playback to a background
            # worker so the paint thread never blocks. Commands run in order.
            try:
                self._ensure_worker()
                self._cmd_q.put((key, loop))
            except Exception:
                pass
            return
        try:
            fx = self._fx.get(key)
            if fx is None:
                from PySide6.QtCore import QUrl
                from PySide6.QtMultimedia import QSoundEffect
                fx = QSoundEffect()
                fx.setSource(QUrl.fromLocalFile(self._paths[key]))
                self._fx[key] = fx
            fx.setVolume(self._volume)
            if loop:
                from PySide6.QtMultimedia import QSoundEffect as _QSE
                fx.setLoopCount(_QSE.Infinite)
            fx.play()
        except Exception:
            pass

    def _ensure_worker(self):
        if self._worker is not None and self._worker.is_alive():
            return
        import queue, threading
        if self._cmd_q is None:
            self._cmd_q = queue.Queue()
        self._worker = threading.Thread(target=self._play_worker, daemon=True)
        self._worker.start()

    def _play_worker(self):
        while True:
            key, loop = self._cmd_q.get()
            if key == "__die__" or self._dead:
                break                          # engine shut down — exit thread
            try:
                if key == "music" and not self._music_on:
                    continue                  # music was stopped meanwhile
                alias = self._mci_reopen(key)
                if not alias:
                    continue
                if key == "music" and not self._music_on:
                    # stopped WHILE the device was (slowly) opening — tear the
                    # just-opened alias back down instead of starting it
                    self._mci(f"stop {alias}")
                    self._mci(f"close {alias}")
                    self._open_aliases.discard(alias)
                    continue
                if loop and self._dev.get(alias) == "mpegvideo":
                    self._mci(f"play {alias} from 0 repeat")
                elif loop:
                    self._mci(f"play {alias} from 0")
                    with self._loop_lock:
                        self._loop_aliases.add(alias)
                    self._ensure_loop_watcher()
                else:
                    self._mci(f"play {alias} from 0")
            except Exception:
                pass

    def _stop(self, key):
        try:
            if self._is_win:
                alias = f"sonder_{key}"
                with self._loop_lock:
                    self._loop_aliases.discard(alias)
                # stop AND close, unconditionally. `stop` alone doesn't
                # reliably halt a `play ... repeat`, and gating this on our own
                # bookkeeping could skip the close if the sets ever drifted.
                # Closing frees the device for good; the next play reopens it.
                self._mci(f"stop {alias}")
                self._mci(f"close {alias}")
                self._open_aliases.discard(alias)
            else:
                fx = self._fx.get(key)
                if fx:
                    fx.stop()
        except Exception:
            pass

    def set_volume(self, v):
        """v in 0.0..1.0. Applies live to any playing MCI aliases."""
        self._volume = max(0.0, min(1.0, v))
        try:
            if self._is_win:
                mv = int(self._volume * 1000)
                for alias in list(self._open_aliases):
                    self._mci(f"setaudio {alias} volume to {mv}")
            else:
                for fx in self._fx.values():
                    fx.setVolume(self._volume)
        except Exception:
            pass

    # ---- public one-liners ----------------------------------------------
    def music_start(self):
        self._music_on = True
        self._play("music", loop=True)

    def music_stop(self):
        self._music_on = False
        # drop any queued music-start the worker hasn't run yet, so it can't
        # start the track a moment after we've stopped it
        q = self._cmd_q
        if q is not None:
            try:
                import queue as _q
                keep = []
                while True:
                    try:
                        it = q.get_nowait()
                    except _q.Empty:
                        break
                    if it[0] != "music":
                        keep.append(it)
                for it in keep:
                    q.put_nowait(it)
            except Exception:
                pass
        self._stop("music")

    def silence_all(self):
        """The simple, decisive stop: kill EVERYTHING this sound engine has
        playing, no cleverness. Used when a minigame ends so the soundtrack
        can never survive. `close all` shuts every MCI device we opened in one
        call, whatever its alias or device type, so it doesn't matter which
        audio path (mpegvideo/waveaudio) the music was using."""
        self._music_on = False
        q = self._cmd_q
        if q is not None:                     # empty the whole worker queue
            try:
                import queue as _q
                while True:
                    try:
                        q.get_nowait()
                    except _q.Empty:
                        break
            except Exception:
                pass
        if self._is_win:
            try:
                self._mci("close all")
            except Exception:
                pass
            with self._loop_lock:
                self._loop_aliases.clear()
            self._open_aliases.clear()
        else:
            try:
                for fx in self._fx.values():
                    try:
                        fx.stop()
                    except Exception:
                        pass
            except Exception:
                pass

    def shutdown(self):
        """Kill the whole engine: stop all playback AND end the worker/watcher
        threads. After this the object is dead and the manager drops it, so a
        brand-new engine is built the next time any sound is needed. This is
        the full 'reset' used when a minigame ends — no audio state, thread or
        open device can possibly carry over."""
        self._dead = True
        self._music_on = False
        if self._is_win:
            try:
                self._mci("close all")           # close every device we opened
            except Exception:
                pass
        with self._loop_lock:
            self._loop_aliases.clear()
        self._open_aliases.clear()
        try:
            if self._cmd_q is not None:          # unblock the worker so it exits
                self._cmd_q.put(("__die__", False))
        except Exception:
            pass

    def shot(self):
        self._play("shot")

    def purr(self, loop=False):
        self._play("purr", loop=loop)

    def purr_sleep(self):
        # the sleeping purr; falls back to the petting one if not present
        self._play("purr_sleep" if "purr_sleep" in self._paths else "purr")

    def stop_purr(self):
        self._stop("purr")
        self._stop("purr_sleep")

    def hit(self):
        self._play("hit")


# ---------------------------------------------------------------- manager ----

class _InputBridge(QObject):
    poked = Signal()




def pick_minutes(title, label, initial_min=25):
    """Duration picker with a real HH:MM spinner. Returns minutes or None."""
    from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel,
                                   QTimeEdit, QVBoxLayout)
    from PySide6.QtCore import QTime
    dlg = QDialog()
    dlg.setWindowTitle(title)
    lay = QVBoxLayout(dlg)
    lay.addWidget(QLabel(label))
    t = QTimeEdit()
    t.setDisplayFormat("HH:mm")
    t.setTime(QTime(initial_min // 60, initial_min % 60))
    t.setCurrentSection(QTimeEdit.MinuteSection)
    lay.addWidget(t)
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    lay.addWidget(bb)
    if dlg.exec() != QDialog.Accepted:
        return None
    qt = t.time()
    return qt.hour() * 60 + qt.minute()


class _AudioMeter:
    """System output level 0..1 via WASAPI IAudioMeterInformation."""
    def __init__(self):
        self._meter = None
        self._dead_until = 0.0

    def _init_com(self):
        import ctypes
        from ctypes import POINTER, byref, c_void_p, c_float, c_uint

        class GUID(ctypes.Structure):
            _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16),
                        ("d3", ctypes.c_uint16), ("d4", ctypes.c_ubyte * 8)]

        def guid(txt):
            g = GUID()
            ole = ctypes.windll.ole32
            ole.CLSIDFromString(ctypes.c_wchar_p(txt), byref(g))
            return g

        ole = ctypes.windll.ole32
        ole.CoInitialize(None)
        CLSID_ENUM = guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
        IID_ENUM = guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        IID_METER = guid("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
        enum = c_void_p()
        if ole.CoCreateInstance(byref(CLSID_ENUM), None, 1,
                                byref(IID_ENUM), byref(enum)) != 0:
            raise OSError("no device enumerator")

        def vtbl(obj, idx, restype, *argtypes):
            vt = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
            fn = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vt[idx])
            return fn

        # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender, eConsole)
        get_ep = vtbl(enum, 4, ctypes.c_long, c_uint, c_uint,
                      POINTER(c_void_p))
        dev = c_void_p()
        if get_ep(enum, 0, 0, byref(dev)) != 0:
            raise OSError("no default endpoint")
        # IMMDevice::Activate(iid, CLSCTX_ALL, NULL, &meter)
        activate = vtbl(dev, 3, ctypes.c_long, POINTER(GUID), c_uint,
                        c_void_p, POINTER(c_void_p))
        meter = c_void_p()
        if activate(dev, byref(IID_METER), 23, None, byref(meter)) != 0:
            raise OSError("no meter")
        # IAudioMeterInformation::GetPeakValue(&float)
        self._peak_fn = vtbl(meter, 3, ctypes.c_long,
                             POINTER(c_float))
        self._meter = meter
        self._c_float = c_float
        self._byref = byref

    def peak(self):
        if platform.system() != "Windows":
            return 0.0
        now = time.time()
        if self._meter is None:
            if now < self._dead_until:
                return 0.0
            try:
                self._init_com()
            except Exception:
                self._dead_until = now + 30
                return 0.0
        try:
            v = self._c_float(0.0)
            if self._peak_fn(self._meter, self._byref(v)) != 0:
                raise OSError
            return max(0.0, min(1.0, v.value))
        except Exception:
            self._meter = None          # device changed: re-init later
            self._dead_until = now + 5
            return 0.0


class GuideGlow(QWidget):
    """Small click-through overlay that softly pulses a blue glow around
    the UI element the guide is pointing at — same electric blue as the
    cat's power-eyes. Purely visual; never blocks input."""

    SIZE = 84                               # widget is a square this big

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.resize(self.SIZE, self.SIZE)
        self.until = 0.0

    def show_at(self, x, y, secs=30.0):
        """Center the glow on screen point (x, y)."""
        self.move(int(x) - self.SIZE // 2, int(y) - self.SIZE // 2)
        self.until = time.time() + secs
        if not self.isVisible():
            self.show()
        self.update()

    def tick(self):
        if not self.isVisible():
            return
        if time.time() > self.until:
            self.hide()
            return
        self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        cx = cy = self.SIZE / 2.0
        t = time.time()
        pulse = 0.5 + 0.5 * math.sin(t * 3.2)       # slow breathe 0..1
        base_r = self.SIZE * 0.19
        r = base_r * (1.0 + 0.16 * pulse)
        # layered soft rings, brightest in the middle — the power-eye blues
        for mult, alpha in ((2.1, 26), (1.65, 44), (1.3, 66), (1.0, 92)):
            col = QColor("#56d9ff")
            col.setAlpha(int(alpha * (0.65 + 0.35 * pulse)))
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(cx, cy), r * mult, r * mult)
        core = QColor("#3ec8ff")
        core.setAlpha(150)
        p.setBrush(core)
        p.drawEllipse(QPointF(cx, cy), r * 0.5, r * 0.5)


class DuckHuntGame(QWidget):
    """Hidden easter-egg minigame: ducks fly across the whole screen, click
    to shoot them. A full-screen, frameless, transparent overlay. The cat
    itself stands in the corner with a gun (drawn by the CatWindow); this
    window handles the ducks, score, crosshair and hits."""

    def __init__(self, mgr):
        super().__init__(None, Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.mgr = mgr
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.CrossCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        scr = QGuiApplication.primaryScreen().geometry()
        self.setGeometry(scr)
        self.sw, self.sh = scr.width(), scr.height()
        self.ducks = []          # each: dict(x,y,vx,vy,color,pts,alive,fall,flap)
        self.pops = []           # hit puffs: dict(x,y,t)
        self.score = 0
        self.shots = 0
        self.hits = 0
        self.streak = 0             # consecutive hits without a miss
        self.super_mode = False     # 15-streak → SUPER CAT, 2x points
        self.high = int(mgr.cfg["global"].get("duck_high_score", 0))
        # HUD panel bounds (fixed size, centered at top) — ducks steer clear
        # of this rectangle so they never fly behind the score and become
        # un-clickable. A bit of margin included.
        _pw, _ph = 320, 118
        _px0 = (self.sw - _pw) // 2
        self.panel_rect = (_px0 - 30, 22, _px0 + _pw + 30, 22 + _ph + 46)
        self.spawn_at = 0.0
        self.frame = 0
        self.running = True
        import time as _t0
        self.start_t = _t0.time()
        self.countdown = 3.0            # 3-2-1-GO before ducks appear
        self._img_cache = {}     # (wing_down,color,flip) -> QImage (12 max)
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._step)
        self._tick.start(33)     # ~30 fps
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    # ---- duck lifecycle ------------------------------------------------
    def _spawn(self):
        import random
        # spawn rates: brown 70% (common), blue 20%, red 10% (rare).
        # points: brown 1, blue 2, red 3. base speeds: brown normal,
        # blue slightly faster, red fastest.
        roll = random.random()
        if roll < 0.70:
            color, pts, spd = "brown", 1, 5.5
        elif roll < 0.90:
            color, pts, spd = "blue", 2, 8.0
        else:
            color, pts, spd = "red", 3, 11.5
        # difficulty ramp (like Chrome dino): everything speeds up the longer
        # you play — +6% per 10s, capped at 2.2x
        import time as _t
        played = max(0.0, _t.time() - self.start_t - self.countdown)
        diff = min(2.2, 1.0 + played * 0.006)
        spd *= diff
        from_left = random.random() < 0.5
        # keep ducks BELOW the score panel so they're always clickable
        top_limit = max(int(self.sh * 0.08), self.panel_rect[3] + 10)
        y = random.randint(top_limit, int(self.sh * 0.62))
        vx = spd * (1 if from_left else -1) * random.uniform(0.85, 1.25)
        vy = random.uniform(-1.4, -0.4)
        x = -40 if from_left else self.sw + 40
        self.ducks.append(dict(x=float(x), y=float(y), vx=vx, vy=vy,
                               color=color, pts=pts, alive=True,
                               fall=False, flap=0.0))

    def _step(self):
        import time as _t
        if not self.running:
            return
        now = _t.time()
        self.frame += 1
        # 3-2-1-GO! hold everything until the countdown finishes
        if now - self.start_t < self.countdown:
            self.update()
            return
        # keep 2–4 ducks alive
        alive = [d for d in self.ducks if d["alive"] and not d["fall"]]
        # difficulty ramp: more ducks on screen + quicker spawns over time
        played = max(0.0, now - self.start_t - self.countdown)
        max_ducks = 3 + int(played // 20)          # +1 every 20s
        max_ducks = min(max_ducks, 7)
        gap = max(0.28, 0.7 - played * 0.004)      # spawns speed up
        if len(alive) < max_ducks and now >= self.spawn_at:
            self._spawn()
            self.spawn_at = now + gap
        for d in self.ducks:
            d["flap"] = (d["flap"] + 0.35)
            if d["fall"]:
                d["vy"] += 0.9          # gravity after being shot
                d["y"] += d["vy"]
                d["x"] += d["vx"] * 0.3
            else:
                d["x"] += d["vx"]
                d["y"] += d["vy"]
                d["vy"] += 0.02         # gentle bob/gravity
                d["vy"] = min(d["vy"], 1.2)   # never nose-dive
                # if a duck is horizontally under the score panel, keep it
                # BELOW the panel so it can't hide behind it
                px1, _, px2, py2 = self.panel_rect
                dw = sprites.DUCK_W * 4
                over_panel = (d["x"] + dw > px1 and d["x"] < px2)
                ceil = (py2 + 6) if over_panel else self.sh * 0.05
                if d["y"] < ceil:
                    d["y"] = ceil
                    d["vy"] = abs(d["vy"])   # bounce back down
                elif d["y"] > self.sh * 0.70:
                    d["vy"] = -abs(d["vy"])   # bounce back up into the sky
        # cull off-screen
        self.ducks = [d for d in self.ducks
                      if -80 < d["x"] < self.sw + 80 and d["y"] < self.sh + 90]
        self.pops = [p for p in self.pops if now - p["t"] < 0.25]
        self.update()

    # ---- input ---------------------------------------------------------
    def mousePressEvent(self, ev):
        import time as _t
        if _t.time() - self.start_t < self.countdown:
            return                       # not started yet — no shooting
        mx, my = ev.position().x(), ev.position().y()
        self.shots += 1
        # pew! (respects the general Sounds toggle)
        if _sounds_enabled(self.mgr.cfg["global"]):
            sfx = getattr(self.mgr, "_sfx", None)
            if sfx is not None:
                sfx.shot()
        hit = None
        for d in reversed(self.ducks):
            if not d["alive"] or d["fall"]:
                continue
            w = sprites.DUCK_W * 4
            h = sprites.DUCK_H * 4
            if d["x"] <= mx <= d["x"] + w and d["y"] <= my <= d["y"] + h:
                hit = d
                break
        if hit:
            hit["fall"] = True
            hit["alive"] = False
            hit["vy"] = 2.0
            hit["vx"] = 0.0
            # ---- streak → SUPER CAT mode (15 hits in a row, 2x points) ----
            self.streak += 1
            if self.streak == 15 and not self.super_mode:
                self.super_mode = True
                c = self.mgr.primary()
                c.duck_super = True
                c._set_aura_pad(int(c.scale * 14))   # room for the big flame
                c.say("⚡ SUPER CAT!! ⚡", 3)
            self.score += hit["pts"] * (2 if self.super_mode else 1)
            self.hits += 1
            if self.score > self.high:
                self.high = self.score          # live high-score climb
            # satisfying bloop on a hit (Sounds toggle respected)
            if _sounds_enabled(self.mgr.cfg["global"]):
                sfx = getattr(self.mgr, "_sfx", None)
                if sfx is not None:
                    sfx.hit()
            self.pops.append(dict(x=mx, y=my, t=_t.time()))
        else:
            # a miss breaks the streak — and the power, dramatically
            self.streak = 0
            if self.super_mode:
                self.super_mode = False
                c = self.mgr.primary()
                c.duck_super = False
                c._set_aura_pad(0)                   # back to normal window
                c.say("power's gone… 😾", 2)
            self.pops.append(dict(x=mx, y=my, t=_t.time(), miss=True))
        self.update()

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            self.stop()

    def stop(self):
        self.running = False
        self._tick.stop()
        # save the high score across sessions
        if self.high > int(self.mgr.cfg["global"].get("duck_high_score", 0)):
            self.mgr.cfg["global"]["duck_high_score"] = int(self.high)
            save_config(self.mgr.cfg)
        self.hide()
        self.mgr._end_duck_hunt()

    # ---- painting ------------------------------------------------------
    def paintEvent(self, _ev):
        from PySide6.QtGui import QPainter, QColor, QFont, QPen
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        # faint dim so ducks read against any desktop
        p.fillRect(self.rect(), QColor(10, 12, 20, 40))
        for d in self.ducks:
            wing_down = (int(d["flap"]) % 2 == 1)
            flip = d["vx"] < 0
            key = (wing_down, d["color"], flip)
            img = self._img_cache.get(key)
            if img is None:
                img = sprites.render_duck(wing_down, d["color"], 4, flip)
                self._img_cache[key] = img
            if d["fall"]:
                # tip over when shot
                p.save()
                cx = d["x"] + img.width() / 2
                cy = d["y"] + img.height() / 2
                p.translate(cx, cy)
                p.rotate(180)
                p.translate(-cx, -cy)
                p.drawImage(int(d["x"]), int(d["y"]), img)
                p.restore()
            else:
                p.drawImage(int(d["x"]), int(d["y"]), img)
        # hit/miss puffs
        for pop in self.pops:
            col = QColor(255, 90, 60, 180) if pop.get("miss") \
                else QColor(255, 220, 90, 220)
            r = 10
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(pop["x"], pop["y"]), r, r)
        # HUD — retro arcade score panel, CENTERED at the top, drawn with
        # chunky 3x5 pixel glyphs (no smooth font) so it reads as pixel-art.
        # Black box + white stroke so it never blends into a dark wallpaper.
        from PySide6.QtCore import QRectF
        # arcade layout: the CURRENT score big on top, HIGH SCORE small below
        score_s = f"{self.score:06d}"
        hi_s = f"HIGH {self.high:06d}"
        tp, np_, sp = 3, 6, 3          # title / big-score / high-score cell px
        title = "SCORE"
        tw = sprites.pixel_text_width(title, tp)
        nw = sprites.pixel_text_width(score_s, np_)
        hw = sprites.pixel_text_width(hi_s, sp)
        pw_, ph_ = 320, 118
        pw_ = max(pw_, max(tw, nw, hw) + 44)
        px0 = (self.sw - pw_) // 2     # CENTER horizontally
        py0 = 22
        panel = QRectF(px0, py0, pw_, ph_)
        p.setBrush(QColor(6, 8, 12, 235))
        p.setPen(QPen(QColor(210, 210, 215), 3))    # off-white border
        p.drawRoundedRect(panel, 12, 12)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(70, 80, 100), 1))      # inner accent line
        p.drawRoundedRect(QRectF(px0 + 6, py0 + 6, pw_ - 12, ph_ - 12), 8, 8)
        shadow = QColor(0, 0, 0, 170)
        sprites.draw_pixel_text(
            p, title, px0 + (pw_ - tw) // 2, py0 + 18, tp,
            QColor("#6bb8c7"), shadow)          # soft cyan title
        sprites.draw_pixel_text(
            p, score_s, px0 + (pw_ - nw) // 2, py0 + 40, np_,
            QColor("#e6e6e0"), shadow)          # big current score (off-white)
        sprites.draw_pixel_text(
            p, hi_s, px0 + (pw_ - hw) // 2, py0 + 90, sp,
            QColor("#d9a94a"), shadow)          # small high score (amber)
        # tier legend, also pixelated, centered under the panel
        legend = "BROWN 1  BLUE 2  RED 3   CLICK DUCKS  ESC TO QUIT"
        lp = 2
        lw = sprites.pixel_text_width(legend, lp)
        sprites.draw_pixel_text(
            p, legend, (self.sw - lw) // 2, py0 + ph_ + 10, lp,
            QColor("#9aa0ac"), shadow)
        # ⚡ SUPER CAT banner while the 15-streak power is active (flashing)
        if self.super_mode:
            import time as _ts
            pulse = 0.6 + 0.4 * abs(math.sin(_ts.time() * 6))
            sup = "SUPER CAT  X2 POINTS"
            sp2 = 3
            sw3 = sprites.pixel_text_width(sup, sp2)
            col = QColor(110, 200, 255)
            col.setAlphaF(pulse)
            sprites.draw_pixel_text(
                p, sup, (self.sw - sw3) // 2, py0 + ph_ + 26, sp2,
                col, shadow)
        # 3-2-1-GO! countdown, big and centered — in the pixel font
        import time as _t2
        elapsed = _t2.time() - self.start_t
        if elapsed < self.countdown + 0.6:
            remain = self.countdown - elapsed
            txt = str(int(remain) + 1) if remain > 0 else "GO!"
            cpx = 26                       # big pixel cells for the count
            cw = sprites.pixel_text_width(txt, cpx)
            ch = 5 * cpx
            sprites.draw_pixel_text(
                p, txt, (self.sw - cw) // 2, (self.sh - ch) // 2, cpx,
                QColor(255, 255, 255, 240), QColor(0, 0, 0, 150))
            ready = "GET READY!"
            rpx = 5
            rw = sprites.pixel_text_width(ready, rpx)
            sprites.draw_pixel_text(
                p, ready, (self.sw - rw) // 2, int(self.sh * 0.62), rpx,
                QColor(220, 220, 225, 220), QColor(0, 0, 0, 140))


class RockPaperScissorsGame(QWidget):
    """A little rock-paper-scissors match against the cat. Centered pixel-art
    panel: click your move, the cat reveals its own, first-to-nothing endless
    score. Esc quits."""

    MOVES = ["rock", "paper", "scissors"]
    BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}

    def __init__(self, mgr):
        super().__init__(None, Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.mgr = mgr
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus)
        scr = QGuiApplication.primaryScreen().geometry()
        self.setGeometry(scr)
        self.sw, self.sh = scr.width(), scr.height()
        # Panel geometry, computed once here instead of inside paintEvent, so
        # the manager can stand the cat inside it. The panel grows to fit the
        # cat: everything above the stage is a fixed 330px of title, score,
        # buttons and result, then a STAGE band the cat actually stands in,
        # then the footer. Sizing off cat_rect() rather than hardcoding means
        # this still works at every sprite scale in the Size menu.
        self.CONTENT_H = 330                       # title..result block
        self.FOOTER_H = 44                         # footer hint strip
        try:
            cat_h = mgr.primary().cat_rect().height()
        except Exception:
            cat_h = 168                            # scale 6 fallback
        self.STAGE_H = max(190, cat_h + 80)        # floor band + bubble room
        self.PW = 460
        self.PH = min(self.CONTENT_H + self.STAGE_H + self.FOOTER_H,
                      max(360, self.sh - 80))      # never taller than screen
        self.panel = QRect((self.sw - self.PW) // 2,
                           (self.sh - self.PH) // 2,
                           self.PW, self.PH)
        # the line the cat's feet rest on: the top of the footer strip
        self.floor_y = self.panel.bottom() - self.FOOTER_H
        self.you = 0
        self.cat = 0
        self.your_move = None
        self.cat_move = None
        self.result = None          # "win" / "lose" / "tie"
        self.reveal_at = 0.0        # cat "thinking" until this time
        self.buttons = []           # (rect, move) hit targets
        self._last_cat = None       # cat's previous throw (anti-repeat)
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._step)
        self._tick.start(33)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def _step(self):
        import time as _t
        # reveal the cat's move after a short "thinking" beat
        if self.reveal_at and _t.time() >= self.reveal_at:
            self.reveal_at = 0.0
            self.cat_move = self._pick_cat_move()
            if self.your_move == self.cat_move:
                self.result = "tie"
            elif self.BEATS[self.your_move] == self.cat_move:
                self.result = "win"
                self.you += 1
            else:
                self.result = "lose"
                self.cat += 1
            self._last_cat = self.cat_move
            try:
                self.mgr._rps_react(self.result)   # cat reacts, live
            except Exception:
                pass
        self.update()

    def _pick_cat_move(self):
        """Weighted pick — the "less random to feel more random" trick (the
        same idea Apple used for iPod shuffle). True 1/3 randomness clusters,
        so streaks of ties FEEL unfair even though they're fair. We damp the
        two things that read as "not random": a tie (cat matching your move)
        and the cat repeating its own last throw."""
        import random
        w = {m: 1.0 for m in self.MOVES}
        # make ties much less likely than pure chance
        if self.your_move in w:
            w[self.your_move] *= 0.35
        # avoid throwing the same thing twice in a row
        last = getattr(self, "_last_cat", None)
        if last in w:
            w[last] *= 0.6
        moves = list(w)
        return random.choices(moves, weights=[w[m] for m in moves])[0]

    def mousePressEvent(self, ev):
        import time as _t
        if self.reveal_at:          # still thinking, ignore clicks
            return
        pt = ev.position().toPoint()
        for rect, move in self.buttons:
            if rect.contains(pt):
                self.your_move = move
                self.cat_move = None
                self.result = None
                self.reveal_at = _t.time() + 0.7     # cat "thinks"
                return

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            self.stop()

    def stop(self):
        self._tick.stop()
        self.hide()
        self.mgr._end_rps()

    def paintEvent(self, _ev):
        from PySide6.QtGui import QPainter, QColor, QPen, QFont
        from PySide6.QtCore import QRectF, QRect
        import time as _t
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.fillRect(self.rect(), QColor(10, 12, 20, 60))
        # ---- panel ----
        pw_, ph_ = self.PW, self.PH
        px0, py0 = self.panel.left(), self.panel.top()
        p.setBrush(QColor(6, 8, 12, 240))
        p.setPen(QPen(QColor(210, 210, 215), 3))
        p.drawRoundedRect(QRectF(px0, py0, pw_, ph_), 14, 14)
        shadow = QColor(0, 0, 0, 170)
        # title
        title = "ROCK PAPER SCISSORS"
        tw = sprites.pixel_text_width(title, 3)
        sprites.draw_pixel_text(p, title, px0 + (pw_ - tw) // 2, py0 + 30, 3,
                                QColor("#6bb8c7"), shadow)
        # score line  YOU n  CAT n
        score = f"YOU {self.you}   CAT {self.cat}"
        scw = sprites.pixel_text_width(score, 3)
        sprites.draw_pixel_text(p, score, px0 + (pw_ - scw) // 2, py0 + 70, 3,
                                QColor("#d9a94a"), shadow)
        # ---- the three choice buttons (big emoji — instantly readable) ----
        self.buttons = []
        isz = 64                        # button square
        gap = 30
        total = 3 * isz + 2 * gap
        bx = px0 + (pw_ - total) // 2
        by = py0 + 132
        mouse = self.mapFromGlobal(QCursor.pos())
        EMOJI = {"rock": "🪨", "paper": "📄", "scissors": "✂️"}
        emoji_font = QFont("Segoe UI Emoji", 34)
        for move in self.MOVES:
            rect = QRect(bx, by, isz, isz)
            self.buttons.append((rect, move))
            hover = rect.contains(mouse) and not self.reveal_at
            # button frame
            p.setBrush(QColor(24, 28, 38, 235) if not hover
                       else QColor(40, 48, 64, 240))
            p.setPen(QPen(QColor(120, 130, 150) if not hover
                          else QColor("#6bb8c7"), 2))
            # Frame runs 8px above the icon and 28px below it. That bottom
            # skirt is what the label lives in: the 3x5 pixel glyphs are 10px
            # tall at px=2 plus a 1px shadow, so a shorter box left the text
            # bleeding through the border and looking chopped off.
            p.drawRoundedRect(QRectF(bx - 8, by - 8, isz + 16, isz + 36), 8, 8)
            p.setFont(emoji_font)
            p.setPen(QColor(255, 255, 255))
            p.drawText(rect, Qt.AlignCenter, EMOJI[move])
            # label under each
            lbl = move.upper()
            lw = sprites.pixel_text_width(lbl, 2)
            sprites.draw_pixel_text(p, lbl, bx + (isz - lw) // 2, by + isz + 9,
                                    2, QColor("#c0c4cc"))
            bx += isz + gap
        # ---- result area (below the button labels) ----
        ry = by + isz + 104
        if self.reveal_at:
            msg = "CAT IS THINKING"
            col = QColor("#9aa0ac")
        elif self.result:
            # matchup with emoji: 🪨 vs ✂️
            duel = (f"{EMOJI[self.your_move]}  vs  "
                    f"{EMOJI[self.cat_move]}")
            p.setFont(QFont("Segoe UI Emoji", 20))
            p.setPen(QColor("#c0c4cc"))
            p.drawText(QRect(px0, ry - 34, pw_, 30), Qt.AlignHCenter, duel)
            if self.result == "win":
                msg, col = "YOU WIN!", QColor("#7ad17a")
            elif self.result == "lose":
                msg, col = "CAT WINS", QColor("#e06b6b")
            else:
                msg, col = "TIE!", QColor("#d9d97a")
        else:
            msg = "PICK ONE"
            col = QColor("#c0c4cc")
        mw = sprites.pixel_text_width(msg, 4)
        sprites.draw_pixel_text(p, msg, px0 + (pw_ - mw) // 2, ry, 4,
                                col, shadow)
        # footer hint
        fh = QFont("Segoe UI", 11)
        p.setFont(fh)
        p.setPen(QColor(180, 185, 195))
        p.drawText(QRect(px0, py0 + ph_ - 30, pw_, 20),
                   Qt.AlignHCenter, "click your move  ·  Esc to quit")


class BlackjackGame(QWidget):
    """Blackjack against the cat, who deals. Same shape as the RPS panel: a
    centred pixel-art panel with a stage band the cat physically stands on, so
    the dealer is the actual desktop pet rather than a drawing of one.

    Rules are house-standard and deliberately boring: 6-deck-ish shoe (a fresh
    52 reshuffled whenever it runs low), naturals pay on the spot, the cat
    draws to 16 and stands on all 17s. Endless rounds, running score."""

    RANKS = "A23456789TJQK"
    SUITS = "SHDC"
    CW, CH = 54, 78                 # card size

    def __init__(self, mgr):
        super().__init__(None, Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.mgr = mgr
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus)
        scr = QGuiApplication.primaryScreen().geometry()
        self.setGeometry(scr)
        self.sw, self.sh = scr.width(), scr.height()
        # Panel geometry, computed once here and not in paintEvent, so the
        # manager can stand the cat inside it (same contract as RPS).
        #
        # The layout above the stage is FIXED — two card rows, a result line
        # and a button row all have to fit — so unlike RPS the stage is the
        # part that gives way on a short screen. If the cat no longer has a
        # band tall enough to stand in, stage_ok goes False and the manager
        # parks it beside the panel instead. That keeps the cards readable on
        # a 768px laptop at sprite scale 10 rather than clipping them.
        self.PW = 520
        self.CONTENT_H = 406                       # title..buttons block
        self.FOOTER_H = 44
        try:
            cat_h = mgr.primary().cat_rect().height()
        except Exception:
            cat_h = 168                            # scale 6 fallback
        avail = max(400, self.sh - 60)
        # +100 is load-bearing: the cat is wearing a top hat that stands ~4.7
        # sprite-cells above its head, and the speech bubble sits above THAT.
        # At the old +70 the crown crowded the button row.
        want_stage = max(190, cat_h + 100)         # floor + hat + bubble room
        room = avail - self.CONTENT_H - self.FOOTER_H
        self.STAGE_H = max(0, min(want_stage, room))
        self.stage_ok = self.STAGE_H >= 140        # enough to stand the cat in
        self.PH = self.CONTENT_H + self.STAGE_H + self.FOOTER_H
        self.panel = QRect((self.sw - self.PW) // 2,
                           (self.sh - self.PH) // 2,
                           self.PW, self.PH)
        # the line the cat's feet rest on: the top of the footer strip
        self.floor_y = self.panel.bottom() - self.FOOTER_H
        self.you = 0
        self.cat = 0
        self.deck = self._new_deck()
        self.you_cards = []
        self.cat_cards = []
        self.hole_up = False        # is the cat's second card face-up yet
        self.phase = "player"       # player -> dealer -> done
        self.result = None          # win / lose / push, from the PLAYER's POV
        self.msg = None             # headline for the result line
        self.act_at = 0.0           # next dealer draw beat
        self.buttons = []           # (rect, action) hit targets
        self._deal()
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._step)
        self._tick.start(33)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    # ---- cards -----------------------------------------------------------
    def _new_deck(self):
        import random
        d = [(r, s) for r in self.RANKS for s in self.SUITS]
        random.shuffle(d)
        return d

    def _pop(self):
        if len(self.deck) < 15:          # reshuffle before the shoe runs dry
            self.deck = self._new_deck()
        return self.deck.pop()

    @staticmethod
    def _value(cards):
        """Best hand total: aces count 11 until that would bust, then 1."""
        total, aces = 0, 0
        for r, _s in cards:
            if r == "A":
                total += 11
                aces += 1
            elif r in ("T", "J", "Q", "K"):
                total += 10
            else:
                total += int(r)
        while total > 21 and aces:
            total -= 10
            aces -= 1
        return total

    # ---- round flow ------------------------------------------------------
    def _deal(self):
        self.phase = "player"
        self.hole_up = False
        self.result = None
        self.msg = None
        self.act_at = 0.0
        self.you_cards = [self._pop(), self._pop()]
        self.cat_cards = [self._pop(), self._pop()]
        # a natural on either side ends the hand before anyone acts
        if self._value(self.you_cards) == 21 or self._value(self.cat_cards) == 21:
            self._resolve()

    def _hit(self):
        if self.phase != "player":
            return
        self.you_cards.append(self._pop())
        v = self._value(self.you_cards)
        if v > 21:
            self._resolve()                        # bust
        elif v == 21:
            self._stand()                          # nothing left to decide

    def _stand(self):
        import time as _t
        if self.phase != "player":
            return
        self.phase = "dealer"
        self.hole_up = True
        self.act_at = _t.time() + 0.7              # cat turns over its hole card

    def _resolve(self):
        self.hole_up = True
        yv = self._value(self.you_cards)
        cv = self._value(self.cat_cards)
        nat_you = yv == 21 and len(self.you_cards) == 2
        nat_cat = cv == 21 and len(self.cat_cards) == 2
        if yv > 21:
            res, self.msg = "lose", "BUST!"
        elif cv > 21:
            res, self.msg = "win", "CAT BUSTS!"
        elif nat_you and not nat_cat:
            res, self.msg = "win", "BLACKJACK!"
        elif nat_cat and not nat_you:
            res, self.msg = "lose", "CAT HAS BLACKJACK"
        elif yv > cv:
            res, self.msg = "win", "YOU WIN!"
        elif cv > yv:
            res, self.msg = "lose", "CAT WINS"
        else:
            res, self.msg = "push", "PUSH"
        self.result = res
        if res == "win":
            self.you += 1
        elif res == "lose":
            self.cat += 1
        self.phase = "done"
        try:
            self.mgr._cards_react(res)             # cat reacts, live
        except Exception:
            pass

    def _step(self):
        import time as _t
        now = _t.time()
        if self.phase == "dealer" and self.act_at and now >= self.act_at:
            if self._value(self.cat_cards) < 17:   # draws to 16, stands on 17
                self.cat_cards.append(self._pop())
                self.act_at = now + 0.6
            else:
                self.act_at = 0.0
                self._resolve()
        self.update()

    # ---- input -----------------------------------------------------------
    def mousePressEvent(self, ev):
        pt = ev.position().toPoint()
        for rect, action in self.buttons:
            if rect.contains(pt):
                if action == "hit":
                    self._hit()
                elif action == "stand":
                    self._stand()
                elif action == "next":
                    self._deal()
                return

    def keyPressEvent(self, ev):
        k = ev.key()
        if k == Qt.Key_Escape:
            self.stop()
        elif k == Qt.Key_H and self.phase == "player":
            self._hit()
        elif k == Qt.Key_S and self.phase == "player":
            self._stand()
        elif k in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter) \
                and self.phase == "done":
            self._deal()

    def stop(self):
        self._tick.stop()
        self.hide()
        self.mgr._end_cards()

    # ---- painting --------------------------------------------------------
    def _row_geom(self, n):
        """Left edge + per-card step for a centred row of n cards. Cards start
        overlapping once the row would run past the panel, so a six-card hand
        still fits instead of spilling out the sides."""
        step = self.CW + 12
        if n > 1:
            maxw = self.PW - 60
            if self.CW + (n - 1) * step > maxw:
                step = max(18, (maxw - self.CW) // (n - 1))
        total = self.CW + (n - 1) * step
        return self.panel.left() + (self.PW - total) // 2, step

    def _draw_card(self, p, x, y, card, face_up=True):
        from PySide6.QtGui import QColor, QPen
        from PySide6.QtCore import QRectF
        cw, ch = self.CW, self.CH
        if not face_up:
            p.setBrush(QColor(38, 52, 92))
            p.setPen(QPen(QColor(150, 165, 200), 2))
            p.drawRoundedRect(QRectF(x, y, cw, ch), 6, 6)
            back = QColor(72, 92, 140)
            for gy in range(8, ch - 8, 8):         # woven pixel back
                for gx in range(8, cw - 8, 8):
                    p.fillRect(x + gx, y + gy, 4, 4, back)
            return
        rank, suit = card
        col = QColor("#c0392b") if suit in ("H", "D") else QColor("#1c2230")
        p.setBrush(QColor(236, 236, 228))
        p.setPen(QPen(QColor(120, 126, 140), 2))
        p.drawRoundedRect(QRectF(x, y, cw, ch), 6, 6)
        lbl = "10" if rank == "T" else rank
        sprites.draw_pixel_text(p, lbl, x + 7, y + 7, 2, col)
        sprites.draw_suit(p, suit, x + cw - 7 - sprites.SUIT_W * 2, y + 8,
                          2, col)
        big = sprites.SUIT_W * 4                   # centre pip
        sprites.draw_suit(p, suit, x + (cw - big) // 2, y + (ch - big) // 2 + 6,
                          4, col)

    def _draw_button(self, p, rect, label, action, enabled=True):
        from PySide6.QtGui import QColor, QPen
        from PySide6.QtCore import QRectF
        mouse = self.mapFromGlobal(QCursor.pos())
        hover = enabled and rect.contains(mouse)
        if enabled:
            self.buttons.append((rect, action))
        p.setBrush(QColor(40, 48, 64, 240) if hover else QColor(24, 28, 38, 235))
        p.setPen(QPen(QColor("#6bb8c7") if hover else QColor(120, 130, 150), 2))
        p.drawRoundedRect(QRectF(rect.left(), rect.top(),
                                 rect.width(), rect.height()), 8, 8)
        lw = sprites.pixel_text_width(label, 3)
        # 3x5 glyphs at px=3 are 15px tall plus a 1px shadow row — centre on 16
        sprites.draw_pixel_text(
            p, label, rect.left() + (rect.width() - lw) // 2,
            rect.top() + (rect.height() - 16) // 2, 3,
            QColor("#e6e8ec") if enabled else QColor("#5a606c"))

    def paintEvent(self, _ev):
        from PySide6.QtGui import QPainter, QColor, QPen, QFont
        from PySide6.QtCore import QRectF, QRect
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.fillRect(self.rect(), QColor(10, 12, 20, 60))
        pw_, ph_ = self.PW, self.PH
        px0, py0 = self.panel.left(), self.panel.top()
        p.setBrush(QColor(6, 8, 12, 240))
        p.setPen(QPen(QColor(210, 210, 215), 3))
        p.drawRoundedRect(QRectF(px0, py0, pw_, ph_), 14, 14)
        shadow = QColor(0, 0, 0, 170)
        # felt strip behind the two card rows, so the cards read as a table
        p.setBrush(QColor(22, 58, 44, 235))
        p.setPen(QPen(QColor(46, 92, 72), 2))
        p.drawRoundedRect(QRectF(px0 + 18, py0 + 86, pw_ - 36, 212), 10, 10)
        # title
        title = "BLACKJACK"
        tw = sprites.pixel_text_width(title, 3)
        sprites.draw_pixel_text(p, title, px0 + (pw_ - tw) // 2, py0 + 26, 3,
                                QColor("#6bb8c7"), shadow)
        # running score
        score = f"YOU {self.you}   CAT {self.cat}"
        scw = sprites.pixel_text_width(score, 3)
        sprites.draw_pixel_text(p, score, px0 + (pw_ - scw) // 2, py0 + 58, 3,
                                QColor("#d9a94a"), shadow)
        # ---- the cat's hand (hole card down until it's the cat's turn) ----
        cv = self._value(self.cat_cards)
        clab = f"CAT {cv}" if self.hole_up else "CAT"
        sprites.draw_pixel_text(p, clab, px0 + 34, py0 + 94, 2,
                                QColor("#c0c4cc"), shadow)
        cx, step = self._row_geom(len(self.cat_cards))
        for i, card in enumerate(self.cat_cards):
            self._draw_card(p, cx + i * step, py0 + 112, card,
                            face_up=(i != 1 or self.hole_up))
        # ---- your hand ----
        yv = self._value(self.you_cards)
        sprites.draw_pixel_text(p, f"YOU {yv}", px0 + 34, py0 + 200, 2,
                                QColor("#c0c4cc"), shadow)
        yx, ystep = self._row_geom(len(self.you_cards))
        for i, card in enumerate(self.you_cards):
            self._draw_card(p, yx + i * ystep, py0 + 218, card)
        # ---- result line ----
        if self.phase == "dealer":
            msg, col = "CAT DRAWS", QColor("#9aa0ac")
        elif self.phase == "done":
            msg = self.msg or ""
            col = (QColor("#7ad17a") if self.result == "win"
                   else QColor("#e06b6b") if self.result == "lose"
                   else QColor("#d9d97a"))
        else:
            msg, col = "HIT OR STAND", QColor("#c0c4cc")
        mw = sprites.pixel_text_width(msg, 4)
        sprites.draw_pixel_text(p, msg, px0 + (pw_ - mw) // 2, py0 + 312, 4,
                                col, shadow)
        # ---- buttons ----
        self.buttons = []
        by, bh = py0 + 346, 46
        if self.phase == "player":
            bw, gap = 150, 30
            bx = px0 + (pw_ - (2 * bw + gap)) // 2
            self._draw_button(p, QRect(bx, by, bw, bh), "HIT", "hit")
            self._draw_button(p, QRect(bx + bw + gap, by, bw, bh),
                              "STAND", "stand")
        elif self.phase == "done":
            bw = 250
            self._draw_button(p, QRect(px0 + (pw_ - bw) // 2, by, bw, bh),
                              "NEXT HAND", "next")
        else:                                       # dealer is drawing
            bw = 250
            self._draw_button(p, QRect(px0 + (pw_ - bw) // 2, by, bw, bh),
                              "DEALING", "none", enabled=False)
        # footer hint
        p.setFont(QFont("Segoe UI", 11))
        p.setPen(QColor(180, 185, 195))
        p.drawText(QRect(px0, py0 + ph_ - 30, pw_, 20), Qt.AlignHCenter,
                   "H hit  ·  S stand  ·  Space deal  ·  Esc to quit")


class FeedingBowls(QWidget):
    """Two little pixel bowls (food + water) that live on the desktop.
    Drag to place them anywhere; click a bowl to refill it. Levels drain
    over ~24h of real time. When one is empty the cat comes to sit next
    to them and asks nicely. Hidden during fullscreen apps."""

    PX = 3                      # pixel cell size (smaller bowls)
    GAP = 4                     # cells between bowls
    # Two 24x16 grids. K=outline B=body H=highlight M=mound m=mound-dark
    # F=water fill zone  .=transparent
    FOOD_SHAPE = [
        "........................",
        "..........MMMM..........",
        "........MMMMMMMM........",
        "......MMMMmmmmMMMM......",
        "....KKMMmmmmmmmmMMKK....",
        "...KKMmmmmmmmmmmmmMKK...",
        "..KKKKKKKKKKKKKKKKKKKK..",
        "..KBHHHHHBBBBBBBBBBBBK..",
        "..KBHHHHHBBBBBBBBBBBBK..",
        "..KBBBBBBBBBBBBBBBBBBK..",
        "..KBBBBBBBBBBBBBBBBBBK..",
        "...KBBBBBBBBBBBBBBBBK...",
        "....KKBBBBBBBBBBBBKK....",
        "......KKKKKKKKKKKK......",
        ".....KBBK......KBBK.....",
        ".....KKKK......KKKK.....",
    ]
    WATER_SHAPE = [
        "........................",
        "........................",
        "........................",
        "........................",
        "....KKKKKKKKKKKKKKKK....",
        "...KKBBFFFFFFFFFFFFBKK..",
        "..KKKKKKKKKKKKKKKKKKKK..",
        "..KBHHHHHBBBBBBBBBBBBK..",
        "..KBHHHHHBBBBBBBBBBBBK..",
        "..KBBBBBBBBBBBBBBBBBBK..",
        "..KBBBBBBBBBBBBBBBBBBK..",
        "...KBBBBBBBBBBBBBBBBK...",
        "....KKBBBBBBBBBBBBKK....",
        "......KKKKKKKKKKKK......",
        ".....KBBK......KBBK.....",
        ".....KKKK......KKKK.....",
    ]
    BW = 24
    BH = 16

    def __init__(self, mgr):
        super().__init__(None, Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.mgr = mgr
        self.setAttribute(Qt.WA_TranslucentBackground)
        w = (self.BW * 2 + self.GAP) * self.PX
        h = self.BH * self.PX
        self.setFixedSize(w, h)
        pos = mgr.cfg["global"].get("bowl_pos")
        scr = QGuiApplication.primaryScreen().availableGeometry()
        if pos and isinstance(pos, (list, tuple)) and len(pos) == 2:
            x = max(scr.left(), min(int(pos[0]), scr.right() - w))
            y = max(scr.top(), min(int(pos[1]), scr.bottom() - h))
        else:
            # sit on the "floor" (just above the taskbar), a bit in from
            # the right edge — availableGeometry already excludes the taskbar
            x = scr.right() - w - 80
            y = scr.bottom() - h - 6
        self.move(x, y)
        self._drag_off = None
        self._press_pos = None
        self.show()

    # rects of the two bowls in widget coords (for click hit-testing)
    def _bowl_rects(self):
        w1 = self.BW * self.PX
        food = QRect(0, 0, w1, self.BH * self.PX)
        water = QRect(w1 + self.GAP * self.PX, 0, w1, self.BH * self.PX)
        return food, water

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._press_pos = ev.globalPosition().toPoint()
            self._drag_off = self._press_pos - self.pos()

    def mouseMoveEvent(self, ev):
        if self._drag_off is not None:
            self.move(ev.globalPosition().toPoint() - self._drag_off)

    def mouseReleaseEvent(self, ev):
        if self._press_pos is None:
            return
        moved = (ev.globalPosition().toPoint() - self._press_pos
                 ).manhattanLength()
        if moved < 6:
            food, water = self._bowl_rects()
            pt = ev.position().toPoint()
            g = self.mgr.cfg["global"]
            if food.contains(pt):
                g["food_level"] = 1.0
                self.mgr._bowl_refilled("food")
            elif water.contains(pt):
                g["water_level"] = 1.0
                self.mgr._bowl_refilled("water")
            save_config(self.mgr.cfg)
        else:
            self.mgr.cfg["global"]["bowl_pos"] = [self.x(), self.y()]
            save_config(self.mgr.cfg)
        self._press_pos = None
        self._drag_off = None
        self.update()

    def contextMenuEvent(self, ev):
        from PySide6.QtWidgets import QMenu
        g = self.mgr.cfg["global"]
        m = QMenu()
        fill = m.addAction("Fill both bowls 🥣")
        m.addSeparator()
        hide = m.addAction("Hide when an app is open")
        hide.setCheckable(True)
        hide.setChecked(g.get("bowl_hide_apps", False))
        m.addSeparator()
        off = m.addAction("Turn off feeding")
        chosen = m.exec(ev.globalPos())
        if chosen is fill:
            g["food_level"] = 1.0
            g["water_level"] = 1.0
            save_config(self.mgr.cfg)
            self.mgr._bowl_refilled("food")
            self.update()
        elif chosen is hide:
            g["bowl_hide_apps"] = not g.get("bowl_hide_apps", False)
            save_config(self.mgr.cfg)
        elif chosen is off:
            self.mgr.toggle_feeding()

    def _draw_bowl(self, p, ox, level, is_water):
        from PySide6.QtGui import QColor
        px = self.PX
        outline = QColor("#141418")
        # metallic steel bowl body (both bowls) with a lighter sheen highlight
        if is_water:
            body, body_hi = QColor("#9aa4b0"), QColor("#d5dbe2")
            fill, shine = QColor("#4f9fd8"), QColor("#8cc6ea")
            grid = self.WATER_SHAPE
        else:
            body, body_hi = QColor("#9aa4b0"), QColor("#d5dbe2")
            grid = self.FOOD_SHAPE
        mound = QColor("#96602d")       # kibble mound
        mound_d = QColor("#734820")
        # water fill zone (F) shows from the bottom up by level
        f_rows = [y for y, row in enumerate(grid) if "F" in row]
        if f_rows:
            top_f, bot_f = min(f_rows), max(f_rows)
            span = bot_f - top_f + 1
            filled = int(round(level * span))
            fill_start = bot_f - filled + 1
        else:
            fill_start = 999
        for y, row in enumerate(grid):
            for x, ch in enumerate(row):
                X, Y = ox + x * px, y * px
                if ch == "K":
                    p.fillRect(X, Y, px, px, outline)
                elif ch == "B":
                    p.fillRect(X, Y, px, px, body)
                elif ch == "H":
                    p.fillRect(X, Y, px, px, body_hi)
                elif ch == "M":
                    p.fillRect(X, Y, px, px, mound)
                elif ch == "m":
                    p.fillRect(X, Y, px, px, mound_d)
                elif ch == "F":
                    if level > 0 and y >= fill_start:
                        c = shine if (x + y) % 4 == 0 else fill
                        p.fillRect(X, Y, px, px, c)

    def paintEvent(self, _ev):
        from PySide6.QtGui import QPainter
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        g = self.mgr.cfg["global"]
        food_lv = float(g.get("food_level", 1.0))
        water_lv = float(g.get("water_level", 1.0))
        self._draw_bowl(p, 0, food_lv, False)
        self._draw_bowl(p, (self.BW + self.GAP) * self.PX, water_lv, True)


class GuardBeam(QWidget):
    """Full-screen click-through overlay: a red search beam that sweeps
    around while guard mode is on. Purely visual; never blocks input."""

    def __init__(self, mgr):
        super().__init__(None, Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.mgr = mgr
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._phase = 0.0

    def _apply_geometry(self):
        scr = (self.mgr.primary().screen()
               or QGuiApplication.primaryScreen())
        self.setGeometry(scr.geometry())

    def tick(self):
        if not self.mgr.cfg["global"].get("guard_mode", False):
            if self.isVisible():
                self.hide()
            return
        if not self.isVisible():
            self._apply_geometry()
            self.show()
        self._phase = time.time()
        self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        # beam originates from a flashlight in the cat's paw (lower part of
        # the sprite), sweeping across the desktop at a shallow angle
        cat = self.mgr.primary()
        try:
            cr = cat.geometry()
            scale = max(1, cat.scale)
            lens = getattr(cat, "_torch_lens", (24, 21))
            # the sprite is drawn at (side, TOP_MARGIN) inside the window,
            # scaled by grow — the lens position must include all of that
            ox = (cr.left() + cat.side
                  + int((lens[0] + 0.5) * scale * cat.grow) - self.x())
            oy = (cr.top() + TOP_MARGIN
                  + int((lens[1] + 1.0) * scale * cat.grow) - self.y())
            tp = getattr(cat, "_torch_px", None)
            if tp and cat._new_art():           # new art: the drawn lens
                ox = cr.left() + tp[0] - self.x()
                oy = cr.top() + tp[1] - self.y()
        except Exception:
            ox, oy = w // 2, h // 2
        t = self._phase
        # sweep like a held flashlight: aim outward-and-down toward the
        # side the torch is held on, panning a moderate arc around it
        try:
            ang = cat._guard_beam_angle(t)
        except Exception:
            ang = 0.62
        length = math.hypot(w, h)
        spread = 0.11
        a1, a2 = ang - spread, ang + spread
        p1 = QPointF(ox + math.cos(a1) * length, oy + math.sin(a1) * length)
        p2 = QPointF(ox + math.cos(a2) * length, oy + math.sin(a2) * length)
        cone = QPolygonF([QPointF(ox, oy), p1, p2])
        # soft red glow cone
        flick = 0.5 + 0.5 * abs(math.sin(t * 9))
        col = QColor(255, 40, 40)
        col.setAlphaF(0.10 + 0.06 * flick)
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawPolygon(cone)
        # brighter inner core line
        core = QColor(255, 80, 80)
        core.setAlphaF(0.22 + 0.12 * flick)
        p.setBrush(core)
        inner = QPolygonF([QPointF(ox, oy),
                           QPointF(ox + math.cos(ang - 0.05) * length,
                                   oy + math.sin(ang - 0.05) * length),
                           QPointF(ox + math.cos(ang + 0.05) * length,
                                   oy + math.sin(ang + 0.05) * length)])
        p.drawPolygon(inner)
        # a red dot where the beam "lands" (near the bottom / cursor area)
        land_r = min(h * 0.7, length * 0.7)
        lx = ox + math.cos(ang) * land_r
        ly = oy + math.sin(ang) * land_r
        dot = QColor(255, 30, 30)
        dot.setAlphaF(0.5 + 0.4 * flick)
        p.setBrush(dot)
        p.drawEllipse(QPointF(lx, ly), 10, 10)


class BubbleWindow(QWidget):
    """A speech bubble in its own window: stretches to fit long text
    (AI answers), floats above the cat, follows it, ignores the mouse."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.text = ""
        self.full_text = ""
        self._chars = 0
        self._type_done = True
        self._type_start = 0.0
        self.color = None
        self.until = 0.0
        self.cat = None
        self._pad = 14
        self._tail = 10
        self._margin = 8                   # room for a soft drop shadow

    def show_for(self, cat, text, secs, color=None):
        self.cat = cat
        self.full_text = text
        self.text = ""
        self._chars = 0
        self._type_done = False
        self._type_start = time.time()
        self.color = color
        # the bubble stays up long enough to type out AND then be read
        type_secs = min(2.6, len(text) * 0.022)
        self.until = time.time() + secs + type_secs
        scr = (cat.screen() or QGuiApplication.primaryScreen()).geometry()
        # a comfortable reading width — not so narrow that a short sentence
        # gets crammed onto many stubby lines
        maxtext = max(240, min(460, scr.width() // 2))
        fm = QFontMetrics(QFont("Arial", 10))
        # size to the FULL text so the box doesn't jump while typing; the
        # extra width keeps words off the rounded corners
        br = fm.boundingRect(QRect(0, 0, maxtext, 2000),
                             Qt.TextWordWrap | Qt.AlignLeft, text)
        m = self._margin
        tw = br.width() + 6
        self._tr = QRect(self._pad + m, self._pad + m, tw, br.height() + 2)
        self.resize(tw + self._pad * 2 + m * 2,
                    br.height() + 2 + self._pad * 2 + self._tail + m * 2)
        self.reposition()
        self.show()
        self.update()

    def _advance_type(self):
        if self._type_done:
            return
        # ~45 chars/sec, revealing whole words feels nicer than char-by-char
        elapsed = time.time() - self._type_start
        target = int(elapsed * 48)
        if target >= len(self.full_text):
            self.text = self.full_text
            self._type_done = True
        else:
            # extend to the next space so words pop in whole
            n = target
            ft = self.full_text
            while n < len(ft) and ft[n] not in " \n":
                n += 1
            self.text = ft[:n]
        self._chars = len(self.text)

    def reposition(self):
        c = self.cat
        if c is None:
            return
        scr = (c.screen() or QGuiApplication.primaryScreen()).geometry()
        x = c.x() + c.width() // 2 - self.width() // 2
        x = max(scr.left() + 2, min(x, scr.right() - self.width() - 2))
        y = c.y() - self.height() + int(TOP_MARGIN * 0.8) + self._margin
        y = max(scr.top() + 2, y)
        self.move(x, y)

    def tick(self):
        if not self.isVisible():
            return
        if not self._type_done:
            self._advance_type()
            self.update()
        if time.time() > self.until or self.cat is None:
            self.hide()
            self.cat = None
            return
        self.reposition()

    def paintEvent(self, _ev):
        from PySide6.QtGui import QPainterPath
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        m = self._margin
        w = self.width() - m * 2
        h = self.height() - self._tail - m * 2
        r = 12                                     # corner radius
        cx = m + w // 2
        by = m + h                                 # bubble bottom (tail base)

        # one path = rounded body + a tail merged into the bottom edge, so
        # there's no seam where they meet
        path = QPainterPath()
        path.addRoundedRect(m, m, w, h, r, r)
        tail = QPainterPath()
        tw = 9
        tail.moveTo(cx - tw, by - 1)
        tail.lineTo(cx + tw, by - 1)
        tail.lineTo(cx + 1, by + self._tail)
        tail.lineTo(cx - 1, by + self._tail)
        tail.closeSubpath()
        path = path.united(tail)

        # soft drop shadow: a few offset, fading fills behind the shape
        for i, a in ((6, 22), (4, 34), (2, 44)):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, a))
            p.save()
            p.translate(0, i)
            p.drawPath(path)
            p.restore()

        bg = QColor(self.color) if self.color \
            else QColor(255, 253, 246, 252)
        fg = QColor("#ffffff") if self.color else QColor("#3a2f26")
        border = QColor(255, 255, 255, 90) if self.color \
            else QColor(70, 52, 40, 60)
        p.setPen(QPen(border, 1.5))
        p.setBrush(bg)
        p.drawPath(path)

        p.setPen(fg)
        p.setFont(QFont("Arial", 10))
        shown = self.text
        if not self._type_done and (int(time.time() * 2) & 1):
            shown = shown + "▏"                    # slim blinking caret
        p.drawText(self._tr, Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignVCenter,
                   shown)


class AskBox(QWidget):
    """A speech-bubble-styled prompt that floats above the cat: cream
    paper, rounded, with a tail pointing down at the cat (Ctrl+Space)."""

    _PAD = 13
    _TAIL = 15
    _GLOW = 10                             # transparent halo margin

    def __init__(self, mgr):
        super().__init__(None, Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.mgr = mgr
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.cat = None
        # a paper-colored line edit with no chrome — the bubble is the frame
        self.edit = QLineEdit(self)
        self.edit.setFrame(False)
        self.edit.setStyleSheet(
            "QLineEdit{background:transparent;border:none;"
            "color:#40342a;font-family:Arial;font-size:13px;"
            "font-weight:bold;selection-background-color:#f0c891;"
            "selection-color:#40342a;}")
        self.edit.returnPressed.connect(self._send)

    def open_above(self, cat, name):
        self.cat = cat
        self.edit.setPlaceholderText(f"🐾  Ask {name}…   (Esc to close)")
        self.edit.clear()
        fm = QFontMetrics(QFont("Arial", 13))
        w = max(268, fm.horizontalAdvance(
            self.edit.placeholderText()) + 46)
        eh = fm.height() + 12
        g = self._GLOW
        self.resize(w + self._PAD * 2 + g * 2,
                    eh + self._PAD * 2 + self._TAIL + g * 2)
        self.edit.setGeometry(g + self._PAD + 4, g + self._PAD,
                              w - 8, eh)
        self.reposition()
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.OtherFocusReason)
        self.edit.setFocus(Qt.OtherFocusReason)
        self._force_foreground()
        # some window managers hand focus to a brand-new tool window late;
        # re-grab on the next event-loop turns so the first keystroke lands
        for delay in (0, 30, 90, 180):
            QTimer.singleShot(delay, self._grab_focus)

    def _grab_focus(self):
        if not self.isVisible():
            return
        self.raise_()
        self.activateWindow()
        self._force_foreground()
        self.edit.setFocus(Qt.OtherFocusReason)
        self.edit.setCursorPosition(len(self.edit.text()))

    def _force_foreground(self):
        """On Windows, a background app can't just steal focus — the OS
        foreground lock ignores SetForegroundWindow. Attaching our input
        thread to the current foreground window's thread lets it through,
        so the ask box truly grabs the keyboard and the first keystroke
        lands in it (no click needed)."""
        if platform.system() != "Windows":
            return
        try:
            import ctypes
            u = ctypes.windll.user32
            k = ctypes.windll.kernel32
            hwnd = int(self.winId())
            fg = u.GetForegroundWindow()
            cur = k.GetCurrentThreadId()
            fg_thread = u.GetWindowThreadProcessId(fg, None) if fg else 0
            attached = False
            if fg_thread and fg_thread != cur:
                attached = bool(u.AttachThreadInput(fg_thread, cur, True))
            u.BringWindowToTop(hwnd)
            u.SetForegroundWindow(hwnd)
            u.SetFocus(hwnd)
            if attached:
                u.AttachThreadInput(fg_thread, cur, False)
        except Exception:
            pass

    def reposition(self):
        cat = self.cat
        if cat is None:
            return
        scr = (cat.screen() or QGuiApplication.primaryScreen()).geometry()
        x = cat.x() + cat.width() // 2 - self.width() // 2
        y = cat.y() - self.height() + int(TOP_MARGIN * 0.8) + self._GLOW
        x = max(scr.left() + 4, min(x, scr.right() - self.width() - 4))
        y = max(scr.top() + 4, y)
        self.move(x, y)

    def follow_tick(self):
        if self.isVisible() and self.cat is not None:
            self.reposition()

    _PX = 5                                # bubble pixel size (chunky)

    def paintEvent(self, _ev):
        p = QPainter(self)
        paper = QColor("#fbf6ea")
        edge = QColor("#1c1c22")           # thin near-black border
        px = self._PX
        g = self._GLOW
        W = self.width() - g * 2
        H = self.height() - self._TAIL - g * 2
        gw, gh = W // px, H // px
        cxg = gw // 2
        corner = 3

        def inside(gx, gy):
            if corner <= gx < gw - corner or corner <= gy < gh - corner:
                return 0 <= gx < gw and 0 <= gy < gh
            cxr = corner if gx < corner else gw - 1 - corner
            cyr = corner if gy < corner else gh - 1 - corner
            return (gx - cxr) ** 2 + (gy - cyr) ** 2 <= corner ** 2 + 1

        def is_edge(gx, gy):
            return inside(gx, gy) and not (
                inside(gx - 1, gy) and inside(gx + 1, gy)
                and inside(gx, gy - 1) and inside(gx, gy + 1))

        # 1) soft blue glow: smooth rounded halo behind the box (like eyes)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        for i, a in ((5, 26), (3, 40), (1, 70)):
            gl = QColor("#3ec8ff"); gl.setAlpha(a)
            p.setBrush(gl)
            p.drawRoundedRect(g - i, g - i,
                              W + i * 2, H + i * 2,
                              corner * px + i, corner * px + i)
        # 2) crisp pixel box on top
        p.setRenderHint(QPainter.Antialiasing, False)
        tail_cells = []
        for gy in range(gh):
            for gx in range(gw):
                if not inside(gx, gy):
                    continue
                p.fillRect(g + gx * px, g + gy * px, px, px,
                           edge if is_edge(gx, gy) else paper)
        # thin blocky tail (near-black sides), same grid
        for i, half in enumerate((3, 2, 1)):
            gy = gh + i
            for gx in range(cxg - half, cxg + half + 1):
                onedge = gx in (cxg - half, cxg + half) or i == 2
                p.fillRect(g + gx * px, g + gy * px, px, px,
                           edge if onedge else paper)

    def _send(self):
        t = self.edit.text().strip()
        self.hide()
        if t:
            self.mgr.ask_ai(t)

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(ev)


# ------------------------------------------------------------ new-style art --
# The new cat is real pixel art (assets/cat/cat.png, one sheet holding every
# pose) plus assets/cat/cat.json (where each pose sits on the sheet, its feet
# line, its centre line and where its eyes are). Poses are placed in a fixed
# "art box" measured in art pixels and drawn at ART_K * Size screen px per art
# px, so Size 6 shows a ~150 px tall sitting cat just like the classic one.
ART_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "cat")
ART_FILES = ["assets/cat/cat.png", "assets/cat/cat.json"]
ART_BOX_W, ART_BOX_H, ART_GROUND = 460, 340, 332
ART_K = 0.085                      # screen px per art px, per Size step
ART_SCLERA = (252, 243, 222)       # shows where the iris slides away
ART_EYE_MAX = (7.0, 5.0)           # how far a pupil may move (art px, sitting scale)
# poses whose eyes are the round front-facing kind: they get the eye-white +
# moving-pupil kit; every other pose keeps its eyes exactly as drawn
ART_KIT_POSES = {"sit_a", "sit_b", "peek", "type_a", "type_b", "headphones", "dealer",
                 "guard", "blaster", "scroll_1", "scroll_2", "scroll_3",
                 "stretch_mid"} | {"desk_" + a + c for a in ("up", "kl", "km", "kr")
                                   for c in ("", "_c")}


class CatArt:
    """The new-style art sheet. load() returns None when the files are
    missing or broken, and the app then simply draws the classic cat."""

    def __init__(self, sheet, meta):
        self.sheet = sheet
        self.meta = meta
        self.frames = meta["frames"]
        self.sit_h = float(meta.get("sit_h", 300))
        self._full = {}
        self._scaled = {}

    @staticmethod
    def load():
        try:
            with open(os.path.join(ART_DIR, "cat.json"), "r",
                      encoding="utf-8") as f:
                meta = json.load(f)
            sheet = QImage(os.path.join(ART_DIR, "cat.png"))
            if sheet.isNull() or int(meta.get("version", 0)) != 2:
                return None
            ok, _msg = validate_art(meta, sheet.width(), sheet.height())
            if not ok:
                return None
            return CatArt(sheet.convertToFormat(
                QImage.Format_ARGB32_Premultiplied), meta)
        except Exception:
            return None

    def has(self, name):
        return name in self.frames

    def full(self, name, flip=False):
        """Full-resolution pose (mirrored when flip)."""
        key = (name, flip)
        img = self._full.get(key)
        if img is None:
            f = self.frames[name]
            img = self.sheet.copy(f["x"], f["y"], f["w"], f["h"])
            if flip:
                img = img.mirrored(True, False)
            self._full[key] = img
        return img

    def place(self, name, flip=False):
        """Top-left of the pose inside the art box, in art px."""
        f = self.frames[name]
        cx = (f["w"] - 1 - f["cx"]) if flip else f["cx"]
        return ART_BOX_W / 2.0 - cx, ART_GROUND - f["gy"]

    def scaled(self, name, k, flip=False, hot=False):
        """The pose smoothly scaled to k screen px per art px, plus its eyes
        (socket masks and the untouched iris patches) at that size."""
        key = (name, round(k, 4), flip, hot)
        hit = self._scaled.get(key)
        if hit is not None:
            return hit
        if len(self._scaled) > 400:
            self._scaled.clear()
        f = self.frames[name]
        src = self.full(name, flip)
        w, h = max(1, round(f["w"] * k)), max(1, round(f["h"] * k))
        img = src.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        img = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        if hot:                                   # overheat: glowing red
            tp = QPainter(img)
            tp.setCompositionMode(QPainter.CompositionMode_SourceAtop)
            tp.fillRect(img.rect(), QColor(255, 40, 20, 110))
            tp.end()
        eyes = []
        kit = self.meta.get("eyekit")
        if kit and name in ART_KIT_POSES and len(f.get("eyes", [])) == 2:
            # empty eye-white (with its outline) over the fur, and a round
            # pupil that moves inside the white
            for side, e in zip(("l", "r"), sorted(f["eyes"], key=lambda e: e["x"])):
                K = kit[side]
                if flip:
                    K = kit["r" if side == "l" else "l"]
                sc_ = e["w"] / float(K["ref_w"])       # this pose's eye size
                ew, eh = e["w"], e["h"]
                ex = (f["w"] - e["x"] - ew) if flip else e["x"]
                fill = self.sheet.copy(e["fill"][0], e["fill"][1], ew, eh)
                white = self.sheet.copy(K["white"][0], K["white"][1], K["w"], K["h"])
                inner = self.sheet.copy(K["inner"][0], K["inner"][1], K["w"], K["h"])
                pupil = self.sheet.copy(K["pupil"][0], K["pupil"][1], K["pw"], K["ph"])
                if flip:
                    fill = fill.mirrored(True, False)
                kk = k * sc_
                def _s(im, w, h, fast=False):
                    return im.scaled(max(1, round(w)), max(1, round(h)),
                                     Qt.IgnoreAspectRatio,
                                     Qt.FastTransformation if fast
                                     else Qt.SmoothTransformation)
                fill = _s(fill, ew * k, eh * k)
                white = _s(white, K["w"] * kk, K["h"] * kk)
                inner = _s(inner, K["w"] * kk, K["h"] * kk, fast=True)
                pupil = _s(pupil, K["pw"] * kk, K["ph"] * kk)
                ccx = ex + ew / 2.0                  # eye centre (art px)
                ccy = e["y"] + eh / 2.0
                wx = (ccx - K["cx"] * sc_) * k
                wy = (ccy - K["cy"] * sc_) * k
                rx = K["icx"] * kk - pupil.width() / 2.0
                ry = K["icy"] * kk - pupil.height() / 2.0
                mx, my = ART_EYE_MAX[0] * kk, ART_EYE_MAX[1] * kk
                if hot:
                    for im_ in (fill, white, pupil):
                        tp = QPainter(im_)
                        tp.setCompositionMode(QPainter.CompositionMode_SourceAtop)
                        tp.fillRect(im_.rect(), QColor(255, 40, 20, 110))
                        tp.end()
                eyes.append((ex * k, e["y"] * k, fill, wx, wy, white, inner,
                             pupil, rx, ry, mx, my))
        hit = (img, eyes)
        self._scaled[key] = hit
        return hit


def validate_art(meta, sheet_w=None, sheet_h=None):
    """Sanity-check cat.json (used at load and by the updater)."""
    try:
        fr = meta["frames"]
        need = ["sit_a", "sit_b", "blink", "yawn", "groom", "type_a",
                "type_b", "sleep", "stretch", "dangle", "peek",
                "run_1", "walk_1", "jump_2"]
        for n in need:
            if n not in fr:
                return False, f"cat.json has no {n} pose"
        for n, f in fr.items():
            for k in ("x", "y", "w", "h", "gy", "cx"):
                if k not in f:
                    return False, f"cat.json: {n} lacks {k}"
            if sheet_w is not None and (f["x"] + f["w"] > sheet_w
                                        or f["y"] + f["h"] > sheet_h):
                return False, f"cat.json: {n} is outside the sheet"
            for e in f.get("eyes", []):
                for k in ("x", "y", "w", "h", "fill"):
                    if k not in e:
                        return False, f"cat.json: bad eye in {n}"
        return True, "ok"
    except Exception as e:
        return False, f"cat.json unreadable ({e})"


CAT_ART = None          # loaded once the QApplication exists (see main)


class _CallBridge(QObject):
    """Marshal callables from worker threads onto the GUI thread."""
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(lambda fn: fn())


class Manager(QObject):
    """Shared services + global state for all cats: input hooks, fullscreen
    detection, agent status, Pomodoro, stretch reminders, tray icon."""

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.cfg = load_config()
        self.anim_test = None
        self.first_run = not os.path.exists(CONFIG_PATH)
        self._call_bridge = _CallBridge()
        if not IS_STORE_BUILD:      # Store build: Microsoft handles updates
            QTimer.singleShot(20000, lambda: self.check_updates(manual=False))
        self._audio = _AudioMeter()
        self.music_mode = "off"
        self.ai_busy = False
        self.guide_active = False        # 🧭 mid guided-tour session
        self._guide_task = None          # the original "how do I…" question
        self._guide_done = []            # labels of completed steps
        self._ai_hist = []
        self._ask_box = None
        self._music_hist = deque(maxlen=24)
        self.music_on = False
        self._music_timer = QTimer()
        self._music_timer.timeout.connect(self._poll_music)
        self._music_timer.start(120)
        self._guard_beam = None
        self._duck_game = None          # easter-egg minigame window
        self._rps_game = None           # rock-paper-scissors window
        self._rps_home = None           # where the cat stood before the match
        self._cards_game = None         # blackjack window
        self._cards_home = None         # where the cat stood before the deal
        self._bowl = None               # feeding bowls window
        self._sfx = None                # lazily-built sound engine
        self._guard_timer = QTimer()
        self._guard_timer.timeout.connect(self._tick_guard)
        self._guard_timer.start(33)
        self._guard_say = 0.0
        self._guard_posted = False
        self._guard_off_at = 0.0
        self._auto_timer = QTimer()
        self._auto_timer.timeout.connect(
            lambda: self.check_updates(manual=False))
        if not IS_STORE_BUILD:      # Store build updates via Microsoft Store
            self._auto_timer.start(1 * 3600 * 1000)   # hourly
        self.sprites_reloads = 0
        self._watch = None
        self._watch_timer = None
        if self.cfg["global"].get("watch_sprites"):
            QTimer.singleShot(500, self._start_watch)
        self._bridge = _InputBridge()
        self._bridge.poked.connect(self._on_input_event)
        self.inputs = InputWatcher(on_event=self._bridge.poked.emit)
        self.inputs.on_ask = lambda: self._call_bridge.call.emit(
            self.open_ask_box)
        self.inputs.on_esc = lambda: self._call_bridge.call.emit(
            self.dismiss_bubble)
        self.inputs.on_update = lambda: self._call_bridge.call.emit(
            lambda: self.check_updates(manual=True))
        self.inputs.on_restart = lambda: self._call_bridge.call.emit(
            self._restart)
        self.fs_detect = FullscreenDetector()
        self.meow = Meow()

        self.fullscreen_active = False
        self._fs_streak = 0
        self.stretch_until = 0.0
        mins = self.cfg["global"]["stretch_minutes"]
        self.next_stretch = time.time() + mins * 60 if mins > 0 else None

        self.pomo_end = None
        self.pomo_kind = None
        self.pomo_loop = None      # (focus_min, break_min) when looping

        self.agent_working = False
        self.agent_label = ""
        self.celebrate_until = 0.0

        self.cats = []
        for i, ccfg in enumerate(self.cfg["cats"]):
            self.cats.append(CatWindow(self, i))

        self.tray = None
        self._make_tray()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)

        if CAT_ART is None:                 # new art missing: fetch it quietly
            QTimer.singleShot(4000, self._heal_art)

        app.aboutToQuit.connect(self.save_all)

    # ------------------------------------------------------------- shared ---
    def primary(self):
        return self.cats[0] if self.cats else None

    # --------------------------------------------------------- settings ----
    def open_settings(self):
        w = getattr(self, "_settings", None)
        if w is None:
            w = self._settings = SettingsWindow(self)
        else:
            w.rebuild()
        w.show()
        w.setWindowState(w.windowState() & ~Qt.WindowMinimized)
        w.raise_()
        w.activateWindow()

    # ------------------------------------------------------------ art style --
    def set_art_style(self, style):
        """'new' or 'classic'. Every cat keeps its feet where they are."""
        if style == "new" and CAT_ART is None:
            self.say_primary("the new look is still downloading… 🐾", 4)
            self._heal_art()
            return
        keep = [(c, c.x() + c.width() // 2, c.y() + c._feet_offset())
                for c in self.cats]
        self.cfg["global"]["art_style"] = style
        save_config(self.cfg)
        for c, cx, fy in keep:
            c._resize_to_sprite()
            c.move(cx - c.width() // 2, fy - c._feet_offset())
            c._sync_float()
            c.update()
        self._make_tray()

    def _heal_art(self):
        """Download assets/cat/cat.png + cat.json when they're missing (an
        older updater only fetched the files it knew about). Runs on a
        worker thread; the cats switch to the new look once it's in."""
        if getattr(self, "_art_healing", False):
            return
        self._art_healing = True
        import threading

        def ui(fn):
            self._call_bridge.call.emit(fn)

        def work():
            import urllib.request
            app_dir = os.path.dirname(os.path.abspath(__file__))
            try:
                blobs = {}
                for name in ART_FILES:
                    req = urllib.request.Request(
                        self.UPDATE_BASE + name,
                        headers={"User-Agent": "SondeRcat"})
                    with urllib.request.urlopen(req, timeout=40) as r:
                        blobs[name] = r.read()
                meta = json.loads(blobs["assets/cat/cat.json"].decode("utf-8"))
                ok, _m = validate_art(meta)
                if not ok or not blobs["assets/cat/cat.png"].startswith(b"\x89PNG"):
                    raise ValueError("bad art download")
                for name, data in blobs.items():
                    dest = os.path.join(app_dir, name)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with open(dest, "wb") as f:
                        f.write(data)

                def done():
                    global CAT_ART
                    CAT_ART = CatArt.load()
                    self._art_healing = False
                    if CAT_ART is not None and self.cfg["global"].get(
                            "art_style", "new") != "classic":
                        self.set_art_style("new")
                ui(done)
            except Exception:
                self._art_healing = False
        threading.Thread(target=work, daemon=True).start()

    def say_primary(self, text, secs=3.0, color=None):
        if self.primary():
            self.primary().say(text, secs, color)

    def _named(self, text):
        n = self.cfg["global"].get("name", "")
        return f"{n}, {text}" if n else text

    def _input_debug(self):
        """Every few seconds, note what the input watchers see (scroll,
        clicks, keys) and what each cat is doing, in input_debug.log next to
        the app. Small, overwritten each time — for tracking down 'the cat
        doesn't react to X' on a real PC."""
        now = time.time()
        if not os.environ.get("SONDERCAT_DEBUG"):
            return
        if now < getattr(self, "_dbg_next", 0):
            return
        self._dbg_next = now + 2.0
        try:
            inp = self.inputs
            nat = getattr(inp, "_native", None)
            lines = [time.strftime("%H:%M:%S"),
                     f"native scroll hook: ok={getattr(nat, 'ok', None)} "
                     f"alive={nat.alive() if nat else None} "
                     f"events={getattr(nat, 'count', None)}",
                     f"touchpad: ok={getattr(getattr(inp, '_touchpad', None), 'ok', None)} "
                     f"events={getattr(getattr(inp, '_touchpad', None), 'count', None)} "
                     f"fingers={getattr(getattr(inp, '_touchpad', None), '_contacts', None)}",
                     f"pynput mouse: {inp.pyn_count} scroll events, "
                     f"alive={bool(inp._ms and inp._ms.is_alive())}",
                     f"last scroll {now - inp.last_scroll:.1f}s ago, "
                     f"last key {now - inp.last_key:.1f}s ago, "
                     f"last click {now - inp.last_click:.1f}s ago"]
            lines.append("shorts: " + str(getattr(self, "_shorts_dbg", "-")))
            for c in self.cats:
                lines.append(f"cat {c.index}: state={c.state} "
                             f"shown={getattr(c, '_art_shown', None)} "
                             f"glide={c.glide_target is not None} "
                             f"perch={c.perch_hwnd} peek={c.peeking}")
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "input_debug.log"), "w",
                      encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
        except Exception as e:
            try:
                with open(os.path.join(os.path.dirname(os.path.abspath(
                        __file__)), "input_debug.log"), "w") as fh:
                    fh.write(f"debug failed: {e!r}\n")
            except Exception:
                pass

    def _check_cmd(self):
        """Another launch (a click on the shortcut) asks us to open
        Settings: answer it so that launch can quietly exit."""
        try:
            mt = os.stat(CMD_PATH).st_mtime
        except Exception:
            return
        if mt == getattr(self, "_cmd_seen", None):
            return
        self._cmd_seen = mt
        try:
            with open(CMD_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if (data.get("cmd") == "settings" and not data.get("ack")
                    and data.get("pid") != os.getpid()
                    and time.time() - float(data.get("t", 0)) < 10):
                data["ack"] = os.getpid()
                with open(CMD_PATH, "w", encoding="utf-8") as f:
                    json.dump(data, f)
                self._cmd_seen = os.stat(CMD_PATH).st_mtime
                self.open_settings()
        except Exception:
            pass

    def tick(self):
        now = time.time()
        self._check_cmd()
        try:
            self._autoclose_tick(now)
        except Exception:
            self._ac_job = None

        # keep the global input hooks alive
        self.inputs.ensure_alive()

        # fullscreen (auto-peek) — debounced so a single stray reading can't
        # tuck the cat; needs the fullscreen state to hold across two checks
        # (~1s) before hiding, but drops the moment it's no longer fullscreen
        raw_fs = (self.cfg["global"]["auto_peek"] and self.fs_detect.check())
        self._fs_streak = (self._fs_streak + 1) if raw_fs else 0
        self.fullscreen_active = self._fs_streak >= 2

        # scroll accumulation decay
        self.inputs.scroll_accum = max(0.0, self.inputs.scroll_accum - 3.0)

        # ---- feeding bowls: drain over ~24h, hide during fullscreen ----
        g = self.cfg["global"]
        if g.get("feeding", False):
            if self._bowl is None:
                self._bowl = FeedingBowls(self)
            last = float(g.get("feed_last", 0)) or now
            dt_h = max(0.0, (now - last) / 3600.0)
            if dt_h > 0.002:                    # update every ~7s of realtime
                drain = dt_h / 24.0             # full → empty in ~24h
                g["food_level"] = max(0.0, float(g.get("food_level", 1.0))
                                      - drain)
                g["water_level"] = max(0.0, float(g.get("water_level", 1.0))
                                       - drain * 1.15)   # water goes a bit faster
                g["feed_last"] = now
                save_config(self.cfg)
                self._bowl.update()
            self._bowl.setVisible(not self._bowls_should_hide())
        elif self._bowl is not None:
            self._bowl.hide()
            self._bowl.deleteLater()
            self._bowl = None

        # pomodoro
        if self.pomo_end is not None:
            remaining = self.pomo_end - now
            if self.tray:
                m, s = divmod(max(0, int(remaining)), 60)
                self.tray.setToolTip(
                    f"{APP_NAME} — {self.pomo_kind} {m:02d}:{s:02d}")
            if remaining <= 0:
                kind = self.pomo_kind
                self.pomo_end = self.pomo_kind = None
                if self.pomo_loop:
                    f, b = self.pomo_loop
                    if kind == "focus":
                        self.pomo_kind, self.pomo_end = "break", now + b * 60
                        self.celebrate(self._named(
                            f"focus done! {b} min break 🎉"))
                    else:
                        self.pomo_kind, self.pomo_end = "focus", now + f * 60
                        self.celebrate(self._named(
                            f"break's over — {f} min focus!"))
                else:
                    self.celebrate(self._named("focus done! Break time? 🎉"
                                               if kind == "focus"
                                               else "break's over — let's go!"))
        elif self.tray and not self.agent_working:
            self.tray.setToolTip(APP_NAME)

        # stretch reminder
        if self.next_stretch and now >= self.next_stretch:
            mins = self.cfg["global"]["stretch_minutes"]
            self.next_stretch = now + mins * 60
            self.stretch_until = now + 6
            for c in self.cats:
                c._unpeek()
            self.say_primary("Stretch time! 🐾  Roll those shoulders", 6)

        # message reminders (persisted)
        rems = self.cfg["global"].get("reminders", [])
        due = [r for r in rems if r[0] <= now]
        if due:
            self.cfg["global"]["reminders"] = [r for r in rems if r[0] > now]
            save_config(self.cfg)
            for (_t, text) in due:
                self.celebrate(self._named(text))
                if self.primary():
                    self.primary().say(self._named(text), 12, "#d9453a")

        # agent status
        kind, label = read_agent_status()
        if kind == "working":
            if not self.agent_working:
                self.agent_working = True
                self.agent_label = label
                self.say_primary(f"{label} is thinking…", 2.5)
            if self.tray:
                self.tray.setToolTip(f"{APP_NAME} — {label} working…")
        elif kind == "done":
            clear_agent_status()
            self.agent_working = False
            self.celebrate(self._named(f"{label} is done! 🎉"))
        elif self.agent_working:
            self.agent_working = False

    # ------------------------------------------------------ self updater --
    UPDATE_BASE = ("https://raw.githubusercontent.com/"
                   "Verisonder/SondeR-Cat/main/")
    UPDATE_FILES = ["sondercat.py", "sprites.py", "sonder_agent.py",
                    "ANIMATIONS.md", "README.md", "requirements.txt",
                    "meow.wav", "sondercat_gray.ico",
                    "sounds/purr_pet.wav", "sounds/purr_sleep.wav"] + ART_FILES

    def _fetch(self, name):
        import urllib.request, urllib.error
        last = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(
                    self.UPDATE_BASE + name,
                    headers={"User-Agent": "SondeRcat"})
                with urllib.request.urlopen(req, timeout=25) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                last = e
                if e.code == 429 or e.code >= 500:
                    time.sleep(4 * (attempt + 1))   # back off, then retry
                    continue
                raise
        raise last

    def _local(self, name):
        try:
            p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             name)
            with open(p, "rb") as f:
                return f.read()
        except Exception:
            return b""

    def _remote_version(self):
        import re
        src = self._fetch("sondercat.py").decode("utf-8")
        m = re.search(r'APP_VERSION = "([^"]+)"', src)
        return (m.group(1) if m else None), src

    @staticmethod
    def _version_tuple(v):
        """'8.10.0' -> (8, 10, 0). Non-numeric parts ignored, missing → 0."""
        parts = []
        for p in str(v or "").split("."):
            digits = "".join(ch for ch in p if ch.isdigit())
            parts.append(int(digits) if digits else 0)
        return tuple(parts) or (0,)

    def _is_newer_version(self, remote_ver):
        """True only when the remote APP_VERSION is a HIGHER numbered version
        than what's installed (e.g. 8.8.0 -> 8.9.0 / 9.0.0). Build-tag-only
        pushes (same version, new build like 0712k) are NOT 'newer'."""
        if not remote_ver:
            return False
        return self._version_tuple(remote_ver) > self._version_tuple(APP_VERSION)

    def check_updates(self, manual=True):
        """Runs in a worker thread; UI messages go through the bridge."""
        if IS_STORE_BUILD:
            # the Microsoft Store keeps this build up to date automatically
            if manual:
                self.say_primary(
                    "the Microsoft Store keeps me updated automatically 🛍️",
                    3)
            return
        if getattr(self, "_update_busy", False):
            if manual:
                self.say_primary("still checking… 🐾", 3)
            return
        self._update_busy = True
        if manual:
            self.say_primary("checking for updates… 🌐", 4)

        def ui(fn):
            self._call_bridge.call.emit(fn)

        def work():
            try:
                self._work_updates(manual, ui)
            finally:
                self._update_busy = False

        import threading
        threading.Thread(target=work, daemon=True).start()

    def _work_updates(self, manual, ui):
            try:
                ver, remote_main = self._remote_version()
            except Exception as e:
                if manual:
                    msg = ("GitHub is rate-limiting — wait a few minutes "
                           "and try again 🐢") if "429" in str(e) \
                        else "couldn't reach GitHub — try later 🌐"
                    ui(lambda: self.say_primary(msg, 5))
                return
            main_bytes = remote_main.encode("utf-8")
            label = f"v{ver}" if ver and ver != APP_VERSION \
                else f"v{APP_VERSION} refresh"
            if not manual:
                # quiet startup probe: compare the two files that change
                changed = main_bytes != self._local("sondercat.py")
                if not changed:
                    try:
                        changed = (self._fetch("sprites.py")
                                   != self._local("sprites.py"))
                    except Exception:
                        return
                if not changed:
                    return
                # AUTO-UPDATE ONLY FOR A NEW NUMBERED VERSION (8.9, 9.0, …).
                # A build-tag-only refresh (same APP_VERSION, new build like
                # 0712k) is NOT auto-installed — the cat stays quiet about it.
                # (first run always pulls the latest to start fresh.)
                is_new_ver = self._is_newer_version(ver)
                if not (is_new_ver or getattr(self, "first_run", False)):
                    return
                auto = self.cfg["global"].get("auto_update", True)
                if not (auto or getattr(self, "first_run", False)):
                    ui(lambda: self.say_primary(
                        f"{label} is available! menu → Updates",
                        6))
                    return
                ui(lambda: self.say_primary(
                    "getting the freshest version… ⤓"
                    if getattr(self, "first_run", False)
                    else f"auto-updating to {label}… ⤓", 6))
            try:
                # cheap verdict first: the two files every update touches
                blobs = {"sondercat.py": main_bytes,
                         "sprites.py": self._fetch("sprites.py")}
                if all(blobs[n] == self._local(n) for n in blobs):
                    ui(lambda: self.say_primary(
                        f"you're up to date! (v{APP_VERSION})", 4))
                    return
                # something changed: now fetch the rest and diff everything
                for name in self.UPDATE_FILES:
                    if name not in blobs:
                        blobs[name] = self._fetch(name)
                changed = {n: d for n, d in blobs.items()
                           if d != self._local(n)}
                ui(lambda: self.say_primary(
                    f"found {label}! downloading… ⤓", 8))
                # validate BEFORE touching anything
                compile(blobs["sondercat.py"], "sondercat.py", "exec")
                ns = {"__file__": "sprites.py", "__name__": "sprites"}
                exec(compile(blobs["sprites.py"], "sprites.py", "exec"), ns)
                ok, msg = validate_sprites(ns)
                if not ok:
                    raise ValueError(f"bad sprites in update: {msg}")
                ok, msg = validate_art(json.loads(
                    blobs["assets/cat/cat.json"].decode("utf-8")))
                if not ok or not blobs["assets/cat/cat.png"].startswith(
                        b"\x89PNG"):
                    raise ValueError(f"bad cat art in update: {msg}")
                app_dir = os.path.dirname(os.path.abspath(__file__))
                for name, data in changed.items():
                    dest = os.path.join(app_dir, name)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with open(dest, "wb") as f:
                        f.write(data)
            except Exception as e:
                err = str(e)[:120]
                ui(lambda: self.say_primary(
                    f"update failed, nothing changed ({err})", 6))
                return
            ui(lambda: self.say_primary(
                f"installed {label}! restarting ✨", 3))
            ui(lambda: QTimer.singleShot(1200, self._restart))

    def _restart(self):
        save_config(self.cfg)
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "sondercat.py")
        try:
            subprocess.Popen([sys.executable, script, "--restart"],
                             cwd=os.path.dirname(script))
        except Exception:
            self.say_primary("updated! restart me to finish 🐾", 8)
            return
        # Make certain this process actually dies. If Qt's quit ever hangs we
        # would leave an orphaned cat behind, still holding its audio devices
        # open, and no other process could shut it up. Hard-exit as a backstop.
        import threading

        def _hard_exit():
            time.sleep(3.0)
            os._exit(0)

        threading.Thread(target=_hard_exit, daemon=True).start()
        QApplication.instance().quit()

    # --------------------------------------------------- animation tests --
    def test_parachute(self):
        """Demo the parachute: teleport the cat up near the top of the screen,
        then let it float back down under the canopy."""
        c = self.primary()
        try:
            if c.perch_hwnd is not None or c.perch_pending is not None:
                c._end_perch(go_home=False)
            if c.peeking:
                c._unpeek(cancel=True)
            scr = c.screen() or QGuiApplication.primaryScreen()
            g = scr.availableGeometry()
            c.move(c.x(), g.top() + 4)
            c._sync_float()
            c._parachute_to_ground()
        except Exception:
            pass

    def start_anim_test(self, kind, secs=4.0):
        if kind == "paper":
            self.test_scroll()
            return
        self.anim_test = {"kind": kind, "until": time.time() + secs}
        for c in self.cats:
            if kind == "sleep":
                c.yawn_until = time.time() + 0.9


    # ------------------------------------------- live animation editing --
    def sprites_path(self):
        return os.path.abspath(sprites.__file__)

    def open_donate(self):
        """Open the Ko-fi tip page in the browser — SondeR cat is free; this
        is a fully optional way for happy users to chip in."""
        try:
            import webbrowser
            if not webbrowser.open(KOFI_URL):
                raise RuntimeError("no browser")
            self.say_primary("thank you!! every tip helps 🐾💛", 4)
        except Exception:
            try:
                if platform.system() == "Windows":
                    os.startfile(KOFI_URL)
                elif platform.system() == "Darwin":
                    subprocess.Popen(["open", KOFI_URL])
                else:
                    subprocess.Popen(["xdg-open", KOFI_URL])
                self.say_primary("thank you!! every tip helps 🐾💛", 4)
            except Exception:
                self.say_primary(f"support me here: {KOFI_URL}", 8)

    def open_sprites(self):
        path = self.sprites_path()
        try:
            if platform.system() == "Windows":
                os.startfile(path)
            elif platform.system() == "Darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
            self.say_primary("Edit me! Save the file and I'll update 🎨", 4)
        except Exception:
            self.say_primary(f"My art lives at: {path}", 8)

    def do_reload_sprites(self, announce=True):
        ok, msg = reload_sprites()
        if ok:
            self.sprites_reloads += 1
            for c in self.cats:
                c._frame_cache = {}
                c._resize_to_sprite()
                c.update()
            self._make_tray()
            if announce:
                self.say_primary("Animations reloaded! 🎨", 3)
        else:
            QMessageBox.warning(
                None, "SondeR cat — animation edit rejected",
                "Your last edit to sprites.py has a problem, so I'm "
                "keeping the previous art (nothing crashed!).\n\n"
                f"Problem: {msg}\n\n"
                "Fix that line, save again, and I'll retry.")
        return ok

    def _start_watch(self):
        try:
            from PySide6.QtCore import QFileSystemWatcher
            if self._watch is None:
                self._watch = QFileSystemWatcher()
                self._watch.fileChanged.connect(self._sprites_changed)
            if self.sprites_path() not in self._watch.files():
                self._watch.addPath(self.sprites_path())
        except Exception:
            pass

    def _stop_watch(self):
        try:
            if self._watch:
                for f in self._watch.files():
                    self._watch.removePath(f)
        except Exception:
            pass

    def _sprites_changed(self, _path):
        # editors replace the file on save: debounce, reload, re-arm watch
        if self._watch_timer is None:
            self._watch_timer = QTimer(self)
            self._watch_timer.setSingleShot(True)
            self._watch_timer.timeout.connect(self._watched_reload)
        self._watch_timer.start(350)

    def _watched_reload(self):
        self.do_reload_sprites(announce=True)
        self._start_watch()

    def toggle_watch_sprites(self):
        g = self.cfg["global"]
        g["watch_sprites"] = not g.get("watch_sprites", False)
        save_config(self.cfg)
        if g["watch_sprites"]:
            self._start_watch()
            self.say_primary("Watching sprites.py — save to update me!", 4)
        else:
            self._stop_watch()

    def _on_input_event(self):
        """A key/scroll just happened — react NOW, don't wait for the timer."""
        for c in self.cats:
            if not c.dragging:
                c.tick()

    def celebrate(self, text):
        if _sounds_enabled(self.cfg["global"]):
            self.meow.play()
        now = time.time()
        self.celebrate_until = now + 1.2
        for c in self.cats:
            c._unpeek()
            c.jump_until = now + 1.2
        self.say_primary(text, 6)

    # -------------------------------------------------------------- cats ----
    def add_cat(self):
        src = dict(CAT_DEFAULTS)
        if self.cats:
            src.update(self.cfg["cats"][0])
        used = {c["palette"] for c in self.cfg["cats"]}
        free = [p for p in sprites.PALETTES if p not in used]
        src["palette"] = random.choice(free or list(sprites.PALETTES))
        src["custom_body"] = None
        src["pattern"] = random.choice(sprites.PATTERNS)
        src["pos"] = None
        self.cfg["cats"].append(src)
        cat = CatWindow(self, len(self.cfg["cats"]) - 1)
        self.cats.append(cat)
        cat.say("nyang! 🐾", 2.5)
        self.save_all()

    def remove_cat(self, cat):
        if len(self.cats) <= 1:
            cat.say("I live here now.", 2.5)
            return
        idx = self.cats.index(cat)
        self.cats.pop(idx)
        self.cfg["cats"].pop(idx)
        for i, c in enumerate(self.cats):
            c.index = i
        cat.timer.stop()
        cat.close()
        cat.deleteLater()
        self._make_tray()
        self.save_all()

    def save_all(self):
        for c in self.cats:
            if not c.peeking:
                self.cfg["cats"][c.index]["pos"] = [c.x(), c.y()]
        save_config(self.cfg)

    # -------------------------------------------------------------- tray ----
    def _make_tray(self):
        try:
            p = self.primary()
            icon = QIcon(QPixmap.fromImage(sprites.render_icon(
                p.palette() if p else sprites.PALETTES["orange tabby"],
                p.ccfg["pattern"] if p else "tabby", 4)))
            if p is not None and p._new_art():
                # new style: the cat's face, cropped from the sitting pose
                full = CAT_ART.full("sit_a")
                f = CAT_ART.frames["sit_a"]
                top = f.get("top", 0)
                side = int((f["gy"] - top) * 0.62)
                cx = int(f["cx"])
                face = full.copy(max(0, cx - side // 2), top, side, side)
                icon = QIcon(QPixmap.fromImage(face.scaled(
                    64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
            if self.tray is None:
                self.tray = QSystemTrayIcon(icon)
                self.tray.show()
            else:
                self.tray.setIcon(icon)
            self.tray.setToolTip(APP_NAME)
            if self.primary():
                self._tray_menu = self.primary().build_short_menu()
                self.tray.setContextMenu(self._tray_menu)
        except Exception:
            self.tray = None

    # ------------------------------------------------------- global actions -
    def start_pomodoro(self, mins, kind, loop=None):
        self.pomo_loop = loop
        self.pomo_end = time.time() + mins * 60
        self.pomo_kind = kind
        self.say_primary(("Focus time! " if kind == "focus" else "Break time! ")
                         + f"{mins}:00 🐾", 4)

    def stop_pomodoro(self):
        self.pomo_end = self.pomo_kind = None
        self.pomo_loop = None
        self.say_primary("Timer stopped")

    def set_stretch(self, mins):
        self.cfg["global"]["stretch_minutes"] = mins
        save_config(self.cfg)
        self.next_stretch = time.time() + mins * 60 if mins > 0 else None
        self.say_primary("Stretch reminders off" if mins == 0
                         else f"I'll remind you every {mins} min")

    def set_wiggle_sens(self, key):
        self.cfg["global"]["wiggle_sens"] = key
        save_config(self.cfg)
        self.say_primary(f"Wiggle sensitivity: {key}", 2.5)

    def scroll_doctor(self):
        iw = self.inputs
        n0 = iw._native.count if iw._native else -1
        p0 = iw.pyn_count
        self.say_primary("SCROLL NOW for 5 seconds!", 5)

        def report():
            n = (iw._native.count - n0) if iw._native else -1
            pc = iw.pyn_count - p0
            nat = ("not installed" if n < 0
                   else f"{n} events" + ("" if (iw._native and iw._native.ok)
                                         else " (hook FAILED to install)"))
            QMessageBox.information(
                None, "Scroll doctor",
                f"During the 5-second window I saw:\n\n"
                f"  Native Windows hook:  {nat}\n"
                f"  pynput listener:      {pc} events\n\n"
                + ("Scroll detection is WORKING — if you don't see the "
                   "paper, tell me." if (n > 0 or pc > 0) else
                   "NO scroll events reached me from either hook. "
                   "Something on this PC (antivirus / security software) "
                   "is blocking global mouse hooks. Screenshot this box "
                   "for me."))
        QTimer.singleShot(5200, report)

    def test_scroll(self):
        """Fake a scroll so the user can see the paper animation exists,
        independent of whether the global scroll hook works."""
        self.inputs.last_scroll = time.time() + 3     # hold it for a bit
        self.inputs.scroll_accum = 35
        if not self.inputs.mouse_ok:
            self.say_primary("(my scroll hook is OFF — see About)", 4)

    def toggle_wiggle_hide(self):
        g = self.cfg["global"]
        g["wiggle_hide"] = not g.get("wiggle_hide", True)
        save_config(self.cfg)

    def toggle_laser(self):
        g = self.cfg["global"]
        g["laser_only"] = not g.get("laser_only", True)
        save_config(self.cfg)
        self.say_primary("I only hunt wiggles now!" if g["laser_only"]
                         else "I'll chase any fast cursor!", 2.5)

    def _poll_music(self):
        if not self.cfg["global"].get("dance_music", True):
            self.music_on = False
            self.music_mode = "off"
            return
        # while WE are making noise (purr, game sounds) the mic-style meter
        # can't tell our sound from real music, so FREEZE the current music
        # state rather than touching it — don't turn headphones on because of
        # our own purr, and don't turn them off if real music was already
        # playing (that caused a flicker when petting during music).
        our_sound = (getattr(self.primary(), "_purring", False)
                     or self._duck_game is not None)
        if our_sound:
            return          # leave music_on / music_mode exactly as they are
        self._music_hist.append(self._audio.peak())
        h = list(self._music_hist)
        if len(h) < 12:
            return
        loud = sum(1 for v in h if v > 0.015)
        meter_on = getattr(self, "_meter_on", False)
        if not meter_on and loud >= int(len(h) * 0.7):
            meter_on = True
        elif meter_on and loud <= int(len(h) * 0.15):
            meter_on = False
        self._meter_on = meter_on
        # sound playing -> headphones on; the full dance-with-notes show
        # only if the user enabled it in Behavior
        if not meter_on:
            self.music_mode = "off"
        elif self.cfg["global"].get("dance_on_sound", False):
            self.music_mode = "dance"
        else:
            self.music_mode = "listen"
        self.music_on = self.music_mode == "dance"

    def music_doctor(self):
        t_end = time.time() + 5

        def step():
            if time.time() > t_end:
                self.say_primary("music doctor done 🎧", 2)
                return
            pk = self._audio.peak()
            c = self.primary()
            self.say_primary(
                f"peak {pk:.3f} | sound "
                f"{'ON' if getattr(self, '_meter_on', False) else 'off'}"
                f" | mode {self.music_mode} | state {c.state}",
                0.6)
            QTimer.singleShot(250, step)
        step()

    def _tick_guard(self):
        on = self.cfg["global"].get("guard_mode", False)
        if on and self._guard_off_at and time.time() >= self._guard_off_at:
            # patrol timer elapsed — stand down automatically
            self._guard_off_at = 0.0
            self._guard_timed_out = True
            self.toggle_guard_mode()
            return
        if on and not self._guard_posted:
            # take up position: top-center of the screen, best view 🔭
            self._guard_posted = True
            for c in self.cats:
                try:
                    c.go_to_guard_post()
                except Exception:
                    pass
        elif not on:
            self._guard_posted = False
        if on and self._guard_beam is None:
            self._guard_beam = GuardBeam(self)
        if self._guard_beam is not None:
            self._guard_beam.tick()
        gg = getattr(self, "_guide_glow", None)
        if gg is not None:
            gg.tick()                     # pulse/expire the guide highlight
        if on:
            now = time.time()
            if now - self._guard_say > 6 and random.random() < 0.02:
                self._guard_say = now
                self.say_primary(random.choice([
                    "HALT. who goes there? 🔦", "identify yourself!",
                    "🚨 intruder scan…", "state your business.",
                    "eyes on you. 👁", "perimeter secure… for now."]), 2.5)

    def toggle_guard_mode(self):
        g = self.cfg["global"]
        g["guard_mode"] = not g.get("guard_mode", False)
        save_config(self.cfg)
        CatWindow._HELMET_CACHE.clear()
        if g["guard_mode"]:
            self._end_guide(walk_home=False, quiet=True)   # duty calls
            for c in self.cats:
                c.groom_until = 0.0     # no grooming on duty — focus.
            mins = int(g.get("guard_timer_min", 0) or 0)
            if mins > 0:
                self._guard_off_at = time.time() + mins * 60
                self.say_primary(
                    f"GUARD MODE ENGAGED — {mins} min patrol. 🫡🔦", 3)
            else:
                self._guard_off_at = 0.0
                self.say_primary("GUARD MODE ENGAGED. 🫡🔦", 3)
        else:
            self._guard_off_at = 0.0
            if getattr(self, "_guard_timed_out", False):
                self._guard_timed_out = False
                self.say_primary("patrol over — standing down. 😌🔦", 3)
            else:
                self.say_primary("at ease. 😌", 3)
            if self._guard_beam is not None:
                self._guard_beam.hide()
            for c in self.cats:         # ☂ float back down off the post
                try:
                    if c.glide_target is None and c.perch_hwnd is None \
                            and not c.peeking:
                        c._parachute_to_ground()
                except Exception:
                    pass

    def set_guard_timer(self, minutes):
        """Set the auto-off duration (0 = manual). If guard mode is already
        on, (re)arm the countdown from now."""
        minutes = max(0, int(minutes))
        self.cfg["global"]["guard_timer_min"] = minutes
        save_config(self.cfg)
        if self.cfg["global"].get("guard_mode", False):
            self._guard_off_at = (time.time() + minutes * 60) if minutes else 0.0
            if minutes:
                self.say_primary(f"patrol timer set: {minutes} min. ⏱", 2.5)
            else:
                self.say_primary("patrol timer off — on duty until dismissed.",
                                 2.5)
        else:
            if minutes:
                self.say_primary(
                    f"guard auto-off set to {minutes} min (next patrol). ⏱",
                    2.5)

    def pick_guard_timer(self):
        try:
            from PySide6.QtWidgets import QInputDialog
        except Exception:
            return
        cur = int(self.cfg["global"].get("guard_timer_min", 0) or 0)
        mins, ok = QInputDialog.getInt(
            None, "Guard auto-off timer",
            "Minutes on patrol before standing down\n(0 = stay on until "
            "you switch it off):",
            cur, 0, 720, 1)
        if ok:
            self.set_guard_timer(mins)

    def toggle_hide_mode(self):
        g = self.cfg["global"]
        g["hide_mode"] = not g.get("hide_mode", False)
        save_config(self.cfg)
        if g["hide_mode"]:
            self.say_primary("hiding! untoggle me in the menu to come out 🫣",
                             3)
        else:
            self.exit_hide_mode()

    def exit_hide_mode(self):
        self.cfg["global"]["hide_mode"] = False
        save_config(self.cfg)
        for c in self.cats:
            c.manual_peek = False
            if c.peeking:
                c.peeking = False
                c._saved_pos = None          # no going back: stand here
                try:
                    g = c._ground_point()
                    c.move(g)
                    c._sync_float()
                except Exception:
                    pass
                c.state = IDLE
        self.say_primary("mrrp! 🐾", 2)

    def toggle_dance_on_sound(self):
        g = self.cfg["global"]
        g["dance_on_sound"] = not g.get("dance_on_sound", False)
        save_config(self.cfg)

    def toggle_dance_music(self):
        g = self.cfg["global"]
        g["dance_music"] = not g.get("dance_music", True)
        save_config(self.cfg)

    def toggle_auto_update(self):
        g = self.cfg["global"]
        g["auto_update"] = not g.get("auto_update", True)
        save_config(self.cfg)

    PERCH_FREQS = {
        "rarely":    (300, 600),
        "sometimes": (180, 420),
        "often":     (90, 210),
        "very":      (35, 90),
        "instant":   (2, 5),
    }

    def perch_interval(self):
        key = self.cfg["global"].get("perch_freq", "instant")
        return self.PERCH_FREQS.get(key, self.PERCH_FREQS["often"])

    def set_perch_nap(self, chance):
        self.cfg["global"]["perch_nap_chance"] = chance
        save_config(self.cfg)
        labels = {0.0: "I'll always keep watch up there 👀",
                  0.3: "mostly watching, sometimes napping 👀",
                  0.6: "a balanced mix of naps and watching",
                  0.9: "mostly napping up there 💤"}
        self.say_primary(labels.get(chance, ""), 3)

    def set_perch_freq(self, key):
        g = self.cfg["global"]
        g["perch_freq"] = key
        g["window_perch"] = (key != "off")
        save_config(self.cfg)
        labels = {"off": "I'll stay off your windows",
                  "rarely": "I'll rarely climb up",
                  "sometimes": "I'll sometimes climb up",
                  "often": "I'll often climb your windows 🪟",
                  "very": "I'll climb up a lot! 🪟",
                  "instant": "I'll hop on windows the moment I can! 🪟"}
        self.say_primary(labels.get(key, ""), 3)
        # make the change take effect soon, not after the old long wait
        if key != "off":
            lo, hi = self.perch_interval()
            for c in self.cats:
                c.next_perch_try = time.time() + random.uniform(
                    min(8, lo), min(20, hi))

    def toggle_window_perch(self):
        g = self.cfg["global"]
        g["window_perch"] = not g.get("window_perch", True)

    CORNER_FREQS = {
        "rarely":    (420, 900),
        "sometimes": (180, 420),
        "often":     (90, 210),
        "very":      (40, 100),
    }

    # guide-mode speed/accuracy profiles:
    # (thinking budget, run zoom pass?, web-search grounding?, shot width).
    # Grounding is the slowest + most rate-limited part on free keys, so
    # only Accurate pays for it; smaller screenshots cost fewer input
    # tokens per request.
    GUIDE_QUALITY = {
        "fast":     (0,   False, False, 1280),
        "balanced": (128, True,  False, 1280),
        "accurate": (512, True,  True,  1600),
    }

    def guide_profile(self):
        key = self.cfg["global"].get("guide_quality", "fast")
        return self.GUIDE_QUALITY.get(key, self.GUIDE_QUALITY["fast"])

    def set_guide_quality(self, key):
        self.cfg["global"]["guide_quality"] = key
        save_config(self.cfg)
        nice = {"fast": "Fast", "balanced": "Balanced",
                "accurate": "Accurate"}.get(key, key)
        self.say_primary(f"guide speed set to {nice} 🧭", 3)

    def corner_interval(self):
        key = self.cfg["global"].get("corner_freq", "sometimes")
        return self.CORNER_FREQS.get(key, self.CORNER_FREQS["sometimes"])

    def toggle_corner_stand(self):
        g = self.cfg["global"]
        g["corner_stand"] = not g.get("corner_stand", False)
        save_config(self.cfg)
        if g["corner_stand"]:
            self.say_primary("I'll go chill in a corner now and then. 🧍",
                             3)
            lo, hi = self.corner_interval()
            for c in self.cats:
                c.next_corner_at = time.time() + random.uniform(
                    min(10, lo), min(30, hi))
        else:
            self.say_primary("okay, no more corner-standing.", 3)

    def set_corner_freq(self, key):
        g = self.cfg["global"]
        if key == "never":
            g["corner_stand"] = False
            save_config(self.cfg)
            self.say_primary("okay, no more corner-standing.", 3)
            return
        g["corner_freq"] = key
        g["corner_stand"] = True
        save_config(self.cfg)
        labels = {"rarely": "I'll rarely go stand in a corner",
                  "sometimes": "I'll sometimes go stand in a corner",
                  "often": "I'll often go stand in a corner 🧍",
                  "very": "I'll go corner-standing a lot! 🧍"}
        self.say_primary(labels.get(key, ""), 3)
        lo, hi = self.corner_interval()
        for c in self.cats:
            c.next_corner_at = time.time() + random.uniform(
                min(10, lo), min(30, hi))
        save_config(self.cfg)
        if not g["window_perch"]:
            for c in self.cats:
                if c.perch_hwnd is not None or c.perch_pending is not None:
                    c._end_perch(go_home=True)

    def toggle_gravity(self):
        g = self.cfg["global"]
        g["gravity"] = not g.get("gravity", True)
        save_config(self.cfg)
        if g["gravity"]:
            for c in self.cats:
                c._settle_by_gravity()
            self.say_primary("gravity ON 🪐 (jetpack for high places)", 3)
        else:
            self.say_primary("zero-g! I can float anywhere ✨", 3)

    def toggle_autoclose(self):
        g = self.cfg["global"]
        g["autoclose"] = not g.get("autoclose", False)
        save_config(self.cfg)
        if g["autoclose"] and not g.get("autoclose_list"):
            self.edit_autoclose_list()
        self.say_primary("block list ON 🚫 — I'll close those for you"
                         if g["autoclose"] else "block list off", 3)

    def edit_autoclose_list(self):
        g = self.cfg["global"]
        items = _block_list_dialog(self)
        if items is None:
            return
        g["autoclose_list"] = items
        save_config(self.cfg)
        self.say_primary(f"{len(items)} on my block list 🚫", 3)

    def _autoclose_tick(self, now):
        """Block list: when a listed app or tab shows up, the cat flies over,
        swats the X and it closes."""
        g = self.cfg["global"]
        want_list = g.get("autoclose", False) and g.get("autoclose_list")
        if platform.system() != "Windows" or not (
                want_list or g.get("no_shorts", True)):
            self._ac_job = None
            return
        cat = self.primary()
        if cat is None:
            return
        if getattr(self, "_ac", None) is None:
            try:
                self._ac = WinCloser()
            except Exception:
                return
        ac = self._ac
        job = getattr(self, "_ac_job", None)
        chk = getattr(self, "_ac_check", None)
        if chk and now > chk[1]:
            self._ac_check = None
            try:
                still = ac.u.IsWindow(chk[0]) and ac.u.IsWindowVisible(chk[0])
            except Exception:
                still = False
            if still:
                # the X didn't close it (hides to the tray, or runs as admin):
                # shut the app down instead, and don't keep flying at it
                self.__dict__.setdefault("_ac_stuck", {})[chk[0]] = now
                exe = chk[2] if len(chk) > 2 else None
                if exe and exe.lower() not in WinCloser.NEVER_KILL:
                    import threading
                    threading.Thread(target=WinCloser.kill_exe, args=(exe,),
                                     daemon=True).start()
                else:
                    cat.say("it won't let me close it 😿", 2.5)
        if job is None:
            if now < getattr(self, "_ac_next", 0):
                return
            self._ac_next = now + 1.0
            recent = getattr(self, "_ac_recent", {})
            self._ac_recent = {h: t for h, t in recent.items() if now - t < 8}
            hit = None
            try:
                if g.get("autoclose", False) and g.get("autoclose_list"):
                    hit = ac.find(g["autoclose_list"])
                if not hit and g.get("no_shorts", True):
                    hit = self._shorts_hit(ac)
            except Exception:
                hit = None
            stuck = getattr(self, "_ac_stuck", {})
            if (not hit or hit[0] in self._ac_recent or cat.dragging
                    or now - stuck.get(hit[0], -1e9) < 600):
                return
            hwnd, kind, entry = hit
            if entry == "__shorts__":
                kind = "home"                      # Shorts: off to YT home
            raw = cat._win_rect_raw(hwnd)
            if raw is None:
                return
            dpr = cat._dpr()
            l, t, r, b = (int(v / dpr) for v in raw)
            scr = (QGuiApplication.screenAt(QPoint(r - 20, t + 10))
                   or cat.screen() or QGuiApplication.primaryScreen()
                   ).availableGeometry()
            xb = min(r, scr.right()) - 24                  # the X button
            x = max(scr.left(), min(xb - cat.width() // 2,
                                    scr.right() - cat.width()))
            y = t - cat._feet_offset()                     # stand on the top
            if t - cat._perch_headroom() < scr.top():      # no room: hover
                y = scr.top() - (cat._feet_offset() - cat._perch_headroom())
            if kind == "home":
                # Shorts: fly to YouTube's own Home button (top of the left
                # bar) and paw it, instead of the window's X
                hx, hy = l + 38, t + 128
                x = max(scr.left(), min(hx - cat.width() // 2,
                                        scr.right() - cat.width()))
                y = hy + 30 - cat._feet_offset()
            cat.sleep_at = now + cat.gcfg["sleep_seconds"]   # wide awake
            # forget any nap it was in the middle of (a corner nap would
            # otherwise make it curl up again wherever the job leaves it)
            cat._corner_naps = False
            cat._corner_going = False
            cat._corner_until = 0.0
            cat.perch_asleep = False
            if cat.state == SLEEP:
                cat.state = IDLE
            self._ac_job = {"target": QPoint(x, y), "flying": False,
                            "hwnd": hwnd, "kind": kind, "entry": entry,
                            "t0": now, "step": "go", "title": ac.title(hwnd)}
            exe, _pid = ac.exe(hwnd)
            self._ac_job["exe"] = exe
            if kind in ("app", "tab") and t - cat._perch_headroom() >= scr.top():
                # room above it: land on the top edge, then walk slowly
                # along it to the X
                land_x = max(l, min((l + r) // 2 - cat.width() // 2,
                                    r - cat.width()))
                self._ac_job["target"] = QPoint(land_x, y)
                self._ac_job["walk_to"] = QPoint(x, y)
            elif kind in ("app", "tab"):
                # maximized / no room on top: walk along the floor to its
                # taskbar icon and click that instead
                self._ac_job["target"] = QPoint(
                    max(scr.left(), min((l + r) // 2 - cat.width() // 2,
                                        scr.right() - cat.width())),
                    cat._floor_y())
                self._ac_job["taskbar"] = True
                self._ac_find_taskbar(self._ac_job, exe, ac.title(hwnd), cat)
            if entry == "__shorts__":
                self._shorts_verify(self._ac_job)      # fly only once sure
            return
        if now - job["t0"] > 14 or cat.dragging:
            self._ac_job = None                            # give up
            return
        if job["step"] == "go":
            if job.get("verify", True) is False:           # not a Short after all
                self._shorts_seen.pop((job["hwnd"], job["title"]), None)
                self._ac_job = None
                cat._settle_by_gravity()
                return
            if job.get("verify", True) is None:
                return                                     # still checking
            if not job["flying"]:
                job["flying"] = True
                hb = job.get("home_rect")
                if hb and job["kind"] == "home":          # the real Home button
                    dpr = cat._dpr()
                    hx, hy = (hb[0] + hb[2] / 2) / dpr, (hb[1] + hb[3] / 2) / dpr
                    job["target"] = QPoint(int(hx - cat.width() / 2),
                                           int(hy + 30 - cat._feet_offset()))
                if job.get("tbx") is not None:           # under its button
                    scr = (cat.screen() or QGuiApplication.primaryScreen()
                           ).availableGeometry()
                    job["target"] = QPoint(
                        max(scr.left(), min(job["tbx"] - cat.width() // 2,
                                            scr.right() - cat.width())),
                        cat._floor_y())
                if cat.perch_hwnd is not None:
                    cat._end_perch(go_home=False)
                cat.state = IDLE
                cat._glide_to(job["target"],
                              speed=220 if job.get("taskbar") else 650)
                if job["entry"] != "__shorts__":
                    cat.say(random.choice(["not on my watch 🚫",
                                           "nope. closing that.",
                                           "blocked! 😾"]), 2.0)
                return
            cat.next_perch_try = max(cat.next_perch_try, now + 20)  # on a job
            if cat.glide_target is None and job.get("walk_to") is not None:
                wt_ = job.pop("walk_to")                   # stroll to the X
                if cat.perch_hwnd is not None or cat.perch_pending is not None:
                    cat._end_perch(go_home=False)
                if abs(wt_.x() - cat.x()) > 8:
                    cat._glide_to(wt_, speed=110)
                    cat._jet = False                       # walking, not flying
                    cat._falling = cat._parachute = cat._grav_fall = False
                    return
            if cat.glide_target is None:
                job["step"] = "swat"
                job["t1"] = now
                cat.jump_until = now + 0.45                # the swat / punch
                cat.say("*click* 🐾", 1.2)
                if job["kind"] in ("tab", "home"):
                    try:
                        ac.bring_front(job["hwnd"])
                    except Exception:
                        pass
        elif job["step"] == "swat" and now - job["t1"] > 0.35:
            ok = False
            try:
                if job["entry"] == "__shorts__":            # still that Short?
                    m = ac.title(job["hwnd"]) == job["title"]
                else:
                    m = ac.match([job["entry"]], job["hwnd"])  # still that one?
                if m and job["kind"] == "home":
                    ac.home_rect = job.get("home_rect")
                    ok = ac.close(job["hwnd"], "home_click")
                    job["fallback_at"] = now + 1.5
                elif m:
                    ok = ac.close(job["hwnd"], job["kind"])
            except Exception:
                ok = False
            if not ok and job["kind"] in ("tab", "home"):
                cat.say("couldn't reach that tab 😿", 2.0)
            elif ok and job["kind"] == "home":
                cat.say("no YT Shorts for you 📵", 2.5)
            self._ac_recent = getattr(self, "_ac_recent", {})
            self._ac_recent[job["hwnd"]] = now
            job["step"] = "down"
            job["t2"] = now
        elif job["step"] == "down":
            if not job.get("chute") and now - job["t2"] > 0.3:
                job["chute"] = True
                if not cat._on_floor() and not cat.dragging \
                        and cat.glide_target is None:
                    cat._parachute_to_ground(quiet=True)   # floats back down
            fb = job.get("fallback_at")
            if fb and now > fb:
                job["fallback_at"] = None
                try:
                    # the Home button didn't take us off the Short: use the
                    # address bar instead
                    if ac.title(job["hwnd"]) == job["title"]:
                        ac.bring_front(job["hwnd"])
                        ac.close(job["hwnd"], "home")
                except Exception:
                    pass
            if now - job["t2"] > 0.7 and not job.get("fallback_at"):
                self._ac_job = None
                if job["kind"] == "app" and now - job["t2"] < 5:
                    self._ac_check = (job["hwnd"], now + 1.5,  # did it close?
                                      job.get("exe"))
                if cat.peeking:                            # never stuck up there
                    cat.peeking = False
                    cat.manual_peek = False
                    cat.state = IDLE
                if not cat._on_floor() and not cat.dragging \
                        and cat.glide_target is None:
                    cat._parachute_to_ground(quiet=True)   # floats back down

    def apps_open(self):
        """True while any app window is open on screen (checked every few
        seconds). The cat only naps when you've nothing open."""
        if platform.system() != "Windows":
            return False
        now = time.time()
        if now - getattr(self, "_apps_t", 0) < 4:
            return self._apps_open
        self._apps_t = now
        try:
            if getattr(self, "_ac", None) is None:
                self._ac = WinCloser()
            self._apps_open = self._ac.any_app_open()
        except Exception:
            self._apps_open = False
        return self._apps_open

    def _shorts_hit(self, ac):
        """A browser window whose open tab is a YouTube Short. The window
        title doesn't say, so the page address is read in the background
        (cached per window + title). A bare "YouTube" title is the same for
        Home and for a Short that is still loading, so that one is never
        trusted for long; and every hit is checked again before acting."""
        import threading
        now = time.time()
        cache = self.__dict__.setdefault("_shorts_seen", {})
        if len(cache) > 300:
            cache.clear()
        for hwnd, title in ac.youtube_windows():
            key = (hwnd, title)
            page = re.sub(r"^\(\d+\)\s*", "", title.lower())
            generic = page.split(" - ")[0].strip() == "youtube"
            v = cache.get(key)
            if v is not None and v[0] != "busy" and generic and now - v[1] > 3:
                v = None                                  # re-check it
            if v is not None and v[0] is True:
                return hwnd, "tab", "__shorts__"
            if v is None:
                cache[key] = ("busy", now)

                def look(k=key, h=hwnd):
                    url = WinCloser.browser_url(h).lower()
                    cache[k] = ("/shorts/" in url, time.time())
                    self._shorts_dbg = f"{k[1][:60]!r} -> {url[:90]!r}"
                threading.Thread(target=look, daemon=True).start()
        return None

    def _ac_find_taskbar(self, job, exe, title, cat):
        """In the background: where is this app's taskbar button?"""
        import threading
        job["verify"] = None
        stem = (exe or "")[:-4].lower() if (exe or "").endswith(".exe") else (exe or "").lower()
        words = [w for w in re.split(r"[^a-z0-9]+", title.lower()) if len(w) > 2]

        def look():
            best = None
            for name, x, y, w, h in WinCloser.taskbar_buttons():
                n = name.lower()
                if stem and stem in n.replace(" ", ""):
                    best = (x, y, w, h)
                    break
                if best is None and any(wd in n for wd in words[:3]):
                    best = (x, y, w, h)
            if best:
                dpr = cat._dpr()
                job["tbx"] = int((best[0] + best[2] / 2) / dpr)
            job["verify"] = True
        threading.Thread(target=look, daemon=True).start()

    def _shorts_verify(self, job):
        """Read the address once more right before acting on a Short."""
        import threading

        def look():
            hb = WinCloser.youtube_home_button(job["hwnd"])
            job["home_rect"] = hb
            if job.get("verify") is None:
                url = WinCloser.browser_url(job["hwnd"]).lower()
                job["verify"] = "/shorts/" in url
        seen = self.__dict__.get("_shorts_seen", {}).get(
            (job["hwnd"], job["title"]))
        # just read as a Short a moment ago: no need to read it again
        job["verify"] = True if (seen and seen[0] is True
                                 and time.time() - seen[1] < 4) else None
        threading.Thread(target=look, daemon=True).start()

    def toggle_no_shorts(self):
        g = self.cfg["global"]
        g["no_shorts"] = not g.get("no_shorts", True)
        save_config(self.cfg)
        self.say_primary("no YouTube Shorts 📵 — I'll close them"
                         if g["no_shorts"] else "Shorts allowed… for now", 3)

    def toggle_force_sleep(self):
        g = self.cfg["global"]
        g["force_sleep"] = not g.get("force_sleep", False)
        save_config(self.cfg)
        if g["force_sleep"]:
            self.say_primary("zzz… (untick Deep sleep 💤 in my menu)", 4)
        else:
            for c in self.cats:
                c.sleep_at = time.time() + g["sleep_seconds"]
                c.state = IDLE
            self.say_primary("mrrp! I'm awake 🐾", 3)

    def set_sound_volume(self, v):
        g = self.cfg["global"]
        was_on = g.get("sound_volume", 1.0) > 0
        g["sound_volume"] = round(max(0.0, min(1.0, v)), 2)
        now_on = g["sound_volume"] > 0
        save_config(self.cfg)
        if self._sfx is not None:
            self._sfx.set_volume(g["sound_volume"])
        # the slider IS the on/off control now: dragging to 0 stops the game
        # soundtrack, bringing it back up restarts it if a game is running
        if now_on and not was_on:
            self.meow.play()
            if self._duck_game is not None and self._sfx is not None:
                self._sfx.music_start()
        elif was_on and not now_on and self._sfx is not None:
            self._sfx.music_stop()

    def _bowls_should_hide(self):
        """Bowls always hide on fullscreen; and, if the user turned on the
        'hide when an app is open' option, also whenever a real app window
        has the foreground (not the desktop and not one of our own windows)."""
        if self.fullscreen_active:
            return True
        if not self.cfg["global"].get("bowl_hide_apps", False):
            return False
        if platform.system() != "Windows":
            return False
        try:
            import ctypes
            u = ctypes.windll.user32
            fg = u.GetForegroundWindow()
            if not fg:
                return False
            # the desktop / shell windows → treat as "no app open"
            if fg in (u.GetShellWindow(), u.GetDesktopWindow()):
                return False
            # our own windows (cat, bowls, bubbles) shouldn't count
            own = {int(w.winId()) for w in QApplication.topLevelWidgets()
                   if w.isVisible()}
            if fg in own:
                return False
            return True
        except Exception:
            return False

    def toggle_feeding(self):
        g = self.cfg["global"]
        g["feeding"] = not g.get("feeding", False)
        if g["feeding"]:
            # fresh bowls when the feature is switched on
            g["food_level"] = 1.0
            g["water_level"] = 1.0
            g["feed_last"] = time.time()
            self.primary().say("bowls! 😻 click them to refill", 4)
        save_config(self.cfg)
        # the manager tick creates/destroys the window

    def _bowl_refilled(self, which):
        """The user clicked a bowl to refill it — the cat reacts."""
        c = self.primary()
        c._next_beg = time.time() + random.uniform(60, 120)
        if self._bowl is None:
            return
        # if the cat is close to the bowls, it eats/drinks happily
        try:
            near = (c.frameGeometry().center() -
                    self._bowl.frameGeometry().center()).manhattanLength() < 420
        except Exception:
            near = False
        if near:
            c.say(random.choice(["nom nom nom 😋", "*crunch crunch*",
                                 "*lap lap lap* 💧", "finally!! 😻",
                                 "mmm… 🐟"]) if which == "food" else
                  random.choice(["*lap lap lap* 💧", "fresh! 😻",
                                 "*happy slurping*"]), 3)
        else:
            c.say(random.choice(["ooh, refill! 🥣", "I'll be right there 🐾",
                                 "😻"]), 2.5)
        self._bowl.update()

    def toggle_auto_peek(self):
        self.cfg["global"]["auto_peek"] = not self.cfg["global"]["auto_peek"]
        save_config(self.cfg)

    @staticmethod
    def parse_when(text):
        """'21:30' -> today/tomorrow at that time; '45' -> minutes from now."""
        text = text.strip()
        import re as _re
        m = _re.fullmatch(r"(\d{1,2}):(\d{2})", text)
        if m:
            hh, mm = int(m.group(1)), int(m.group(2))
            if hh > 23 or mm > 59:
                return None
            lt = time.localtime()
            target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                                  hh, mm, 0, 0, 0, -1))
            if target <= time.time():
                target += 24 * 3600
            return target
        if text.isdigit():
            return time.time() + int(text) * 60
        return None

    def dismiss_bubble(self):
        # Esc means "I'm done" — end any guided tour so the glowing
        # power-eyes switch back off.
        if self.guide_active or self._guide_task is not None:
            self._end_guide(walk_home=True, quiet=True)
        bw = getattr(self, "_bubble_win", None)
        if bw is not None and bw.isVisible():
            bw.hide()
            bw.cat = None
        ab = getattr(self, "_ask_box", None)
        if ab is not None and ab.isVisible():
            ab.clearFocus()
            ab.hide()
            ab.setVisible(False)
        # also clear a short inline answer, if one is showing
        p = self.primary()
        if p.bubble_text and time.time() < p.bubble_until:
            p.bubble_until = 0
            p.bubble_text = ""
            p.update()

    def show_big_bubble(self, cat, text, secs, color=None):
        if getattr(self, "_bubble_win", None) is None:
            self._bubble_win = BubbleWindow()
        self._bubble_win.show_for(cat, text, secs, color)

    def open_ask_box(self):
        p = self.primary()
        if self.cfg["global"].get("guard_mode", False):
            # on patrol — no chit-chat
            p.say(random.choice([
                "not now — I'm on duty. 🫡", "busy guarding! ask me later.",
                "can't talk, patrolling. 🔦", "at my post — off duty for Q&A."
            ]), 2.5)
            return
        name = (p.ccfg.get("name") or "").strip()
        if not name:
            p.say("I need a name first! ✏️", 3)
            p.rename_cat()
            name = (p.ccfg.get("name") or "").strip()
            if not name:
                return
        if not self.cfg["global"].get("gemini_key", "").strip():
            p.say("add a Gemini API key first 🔑 (menu → AI)", 5)
            return
        if self._ask_box is None:
            self._ask_box = AskBox(self)
        self._ask_box.open_above(p, name)

    def toggle_screen_vision(self):
        g = self.cfg["global"]
        if not g.get("screen_vision", False):
            # one-time privacy acknowledgement — this feature sends a
            # screenshot to Google, and the free Gemini tier may train on it.
            if not g.get("vision_consent", False):
                ok = QMessageBox.question(
                    None, f"{APP_NAME} — Let me check your screen",
                    "With this on, when you ask the cat about something on "
                    "your screen (\"what's this error?\", \"what does this "
                    "mean?\"), it takes a picture of your screen and sends "
                    "it to Google's Gemini to answer.\n\n"
                    "On the free Gemini tier, Google may use what you send "
                    "to improve their models. So please DON'T ask about "
                    "passwords, private messages, or confidential "
                    "information on screen.\n\n"
                    "The cat only looks when you actually ask about the "
                    "screen — never on its own.\n\n"
                    "Do you understand and want to turn it on?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
                if ok != QMessageBox.Yes:
                    return
                g["vision_consent"] = True
            g["screen_vision"] = True
            save_config(self.cfg)
            self.say_primary(
                "I can peek at your screen when you ask about it now 👀", 4)
        else:
            g["screen_vision"] = False
            # guide mode can't work without screen vision — turning vision
            # off while guide is on would leave it in a broken state, so
            # switch guide off (and end any active tour) too.
            if g.get("guide_mode", False):
                g["guide_mode"] = False
                self._end_guide(walk_home=True, quiet=True)
                save_config(self.cfg)
                self.say_primary(
                    "screen peeking off — guide mode turned off too 👀", 5)
            else:
                save_config(self.cfg)
                self.say_primary("screen peeking off", 4)

    # ------------------------------------------------ guide mode 🧭 --------
    def toggle_guide_mode(self):
        g = self.cfg["global"]
        if not g.get("guide_mode", False):
            if not g.get("screen_vision", False):
                self.say_primary(
                    "guide mode needs 'Let me check your screen 👀' — "
                    "turn that on first!", 5)
                return
            # one-time data-collection acknowledgement: guide mode sends a
            # screenshot of your screen to Google, and the free Gemini tier
            # may use those requests to improve its models.
            if not g.get("guide_consent", False):
                ok = QMessageBox.question(
                    None, f"{APP_NAME} — Guide me on screen (beta)",
                    "Guide mode takes a picture of your screen and sends it "
                    "to Google's Gemini to find what you asked about.\n\n"
                    "On the free Gemini tier, Google may use what you send "
                    "to improve their models. So please DON'T guide over "
                    "passwords, private messages, personal or confidential "
                    "information on screen.\n\n"
                    "It also uses more of your Gemini quota than normal "
                    "chat — each step makes a couple of requests to find "
                    "things accurately — but for personal use you won't get "
                    "near the free-tier limits.\n\n"
                    "This feature is in beta and may not always be accurate.\n\n"
                    "Do you understand and want to turn it on?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
                if ok != QMessageBox.Yes:
                    return
                g["guide_consent"] = True
            g["guide_mode"] = True
            save_config(self.cfg)
            self.say_primary(
                "guide mode ON 🧭 — ask me how to do something "
                "(Ctrl+Space) and I'll walk you there! say 'next' between "
                "steps, 'stop' to end.", 7)
        else:
            g["guide_mode"] = False
            save_config(self.cfg)
            self._end_guide(walk_home=True, quiet=True)
            self.say_primary("guide mode off.", 3)

    def _grab_screen_for_guide(self, maxw=1280):
        """Screenshot as base64 JPEG + the LOGICAL screen geometry, so
        Gemini's normalized coordinates can be mapped back to real window
        positions. Returns (b64, QRect) or (None, None)."""
        try:
            from PySide6.QtCore import QBuffer, QByteArray, QIODevice
            # hide our own glow first — it must not photobomb the screenshot
            # (the model could mistake the blue blob for a UI element)
            gg = getattr(self, "_guide_glow", None)
            if gg is not None and gg.isVisible():
                gg.hide()
                QApplication.processEvents()
            # capture the screen the ACTIVE window is on (multi-monitor):
            # the thing being asked about is almost always in the foreground
            scr = None
            if platform.system() == "Windows":
                try:
                    import ctypes
                    from ctypes import wintypes
                    u = ctypes.windll.user32
                    hwnd = u.GetForegroundWindow()
                    rct = wintypes.RECT()
                    if hwnd and u.GetWindowRect(hwnd, ctypes.byref(rct)):
                        mid = QPoint((rct.left + rct.right) // 2,
                                     (rct.top + rct.bottom) // 2)
                        scr = QGuiApplication.screenAt(mid)
                except Exception:
                    scr = None
            if scr is None:
                scr = (self.primary().screen()
                       or QGuiApplication.primaryScreen())
            geom = scr.geometry()
            pm = scr.grabWindow(0)
            # width comes from the speed profile: bigger = sharper for the
            # model but more input tokens per request
            if pm.width() > maxw:
                pm = pm.scaledToWidth(maxw, Qt.SmoothTransformation)
            # keep the exact image we send, for the zoom-refine pass
            # (QImage is safe to crop/save from the worker thread)
            self._guide_img = pm.toImage()
            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(QIODevice.WriteOnly)
            pm.save(buf, "JPEG", 88)       # higher quality → sharper text/icons
            buf.close()
            import base64
            return base64.b64encode(bytes(ba)).decode(), geom
        except Exception:
            return None, None

    def start_minigame(self, which="duckhunt"):
        """Launch a minigame from the Minigames menu."""
        if which == "duckhunt":
            self._start_duck_hunt()
        elif which == "rps":
            self._start_rps()
        elif which == "cards":
            self._start_cards()

    def _start_rps(self):
        if getattr(self, "_rps_game", None) is not None:
            return
        # one game at a time — close anything else that's running
        if self._duck_game is not None:
            self._duck_game.stop()
        if getattr(self, "_cards_game", None) is not None:
            self._cards_game.stop()
        c = self.primary()
        self._end_guide(walk_home=False, quiet=True)
        c.say(random.choice(["rock, paper, scissors? 🐾", "let's play! ✊✋✌️",
                             "I never lose 😼"]), 4)
        self._rps_game = RockPaperScissorsGame(self)
        # Walk the cat INTO the panel and stand it on the stage floor: dead
        # centre horizontally, feet resting on the footer line. cat_rect()
        # puts the sprite flush with the window's bottom edge and centred
        # across its width, so aligning the window's bottom to floor_y lands
        # the feet exactly on the floor at any sprite scale.
        self._rps_home = QPoint(c.x(), c.y())      # where it was standing
        g = self._rps_game
        tx = g.panel.center().x() - c.width() // 2
        ty = g.floor_y - c.height()
        c.rps_watching = True                      # pin it there for the game
        c._glide_to(QPoint(tx, ty), speed=700)
        c.raise_()                                 # stay above the panel

    def _rps_react(self, result):
        """The cat's live reaction to a round, fired the instant its throw is
        revealed so the bubble lands together with the result on the panel.
        `result` is from the PLAYER's point of view."""
        c = self.primary()
        now = time.time()
        if result == "win":                        # the human won
            c.say(random.choice(["no way 😾", "lucky…", "hmph 😼",
                                 "beginner's luck!", "rematch. now."]), 2.2)
        elif result == "lose":                     # the cat won — gloat + hop
            c.jump_until = max(c.jump_until, now + 0.6)
            c.say(random.choice(["hah! 😼", "I never lose 😹", "too easy",
                                 "get good 😽", "*smug purr*"]), 2.2)
        else:                                      # tie
            c.say(random.choice(["great minds 🤝", "again!", "tie?! 🙀",
                                 "*blinks* 😺"]), 2.0)

    def _end_rps(self):
        self._rps_game = None
        c = self.primary()
        c.rps_watching = False                     # free the idle AI again
        c.say(random.choice(["good game 😺", "again sometime?", "gg 🐾"]), 2.5)
        home = getattr(self, "_rps_home", None)
        if home is not None:
            c._glide_to(home, speed=500)           # wander back where it was
            self._rps_home = None

    def _start_cards(self):
        if getattr(self, "_cards_game", None) is not None:
            return
        # one game at a time — close anything else that's running
        if self._duck_game is not None:
            self._duck_game.stop()
        if getattr(self, "_rps_game", None) is not None:
            self._rps_game.stop()
        c = self.primary()
        self._end_guide(walk_home=False, quiet=True)
        c.say(random.choice(["blackjack? deal me in 🃏", "the house always wins 😼",
                             "hit or stand? 🐾"]), 4)
        self._cards_game = BlackjackGame(self)
        # Stand the cat inside the panel on the stage band, exactly as RPS
        # does: cat_rect() puts the sprite flush with the window's bottom edge
        # and centred across its width, so aligning the window bottom to
        # floor_y lands the feet on the floor at any sprite scale. On a short
        # screen the stage collapses (the card rows can't shrink), and the cat
        # falls back to standing beside the panel instead of inside it.
        self._cards_home = QPoint(c.x(), c.y())
        # 🎩 The top hat towers ~4.0 sprite-cells above the cat's head, which is
        # outside the normal window. Reuse the SUPER CAT aura pad to grow a
        # transparent margin so the crown isn't clipped off. Two things fall out
        # of this for free: the sprite itself does not move on screen (the pad
        # shifts the window, not the cat), and BubbleWindow.reposition anchors
        # to the window top — so the speech bubble rises by the same amount and
        # stops landing on the hat.
        cell = max(1, c.cat_rect().height() // sprites.GRID_H)   # = scale*grow
        c._set_aura_pad(int(cell * 5.0) + 4)
        g = self._cards_game
        if g.stage_ok:
            tx = g.panel.center().x() - c.width() // 2
            ty = g.floor_y - c.height()
        else:
            tx = g.panel.left() - c.width() - 12
            if tx < 0:                             # no room on the left
                tx = g.panel.right() + 12
            ty = g.panel.bottom() - c.height()
        c.cards_watching = True                    # pin it there for the game
        c._glide_to(QPoint(tx, ty), speed=700)
        c.raise_()                                 # stay above the panel

    def _cards_react(self, result):
        """The cat's live reaction to a hand, fired the instant the result is
        settled so the bubble lands with the headline on the panel. `result` is
        from the PLAYER's point of view."""
        c = self.primary()
        now = time.time()
        if result == "win":                        # the human won
            c.say(random.choice(["the deck is rigged 😾", "hmph 😼",
                                 "lucky draw…", "deal again. now.",
                                 "I let you have that one"]), 2.2)
        elif result == "lose":                     # the cat won — gloat + hop
            c.jump_until = max(c.jump_until, now + 0.6)
            c.say(random.choice(["the house always wins 😼", "hah! 😹",
                                 "too easy", "*smug purr*",
                                 "should have stood 😽"]), 2.2)
        else:                                      # push
            c.say(random.choice(["a push 🤝", "nobody wins", "again!",
                                 "*blinks* 😺"]), 2.0)

    def _end_cards(self):
        self._cards_game = None
        c = self.primary()
        c.cards_watching = False                   # free the idle AI again
        c._set_aura_pad(0)                         # hat off, normal window back
        c.say(random.choice(["good game 😺", "cash out already?", "gg 🐾"]), 2.5)
        home = getattr(self, "_cards_home", None)
        if home is not None:
            c._glide_to(home, speed=500)           # wander back where it was
            self._cards_home = None

    def _start_duck_hunt(self):
        if self._duck_game is not None:
            return
        # one game at a time — close anything else that's running
        if getattr(self, "_rps_game", None) is not None:
            self._rps_game.stop()
        if getattr(self, "_cards_game", None) is not None:
            self._cards_game.stop()
        c = self.primary()
        # end anything that owns the cat, then strike the gunner pose in the
        # bottom-left corner
        self._end_guide(walk_home=False, quiet=True)
        if self.cfg["global"].get("guard_mode"):
            self.cfg["global"]["guard_mode"] = False
            save_config(self.cfg)
        c.duck_gunner = True
        c._enter_duck_corner()
        c.say("🦆 DUCK HUNT! click the ducks — Esc to quit", 5)
        self._duck_game = DuckHuntGame(self)
        # optional 8-bit soundtrack (general Sounds toggle)
        if _sounds_enabled(self.cfg["global"]):
            try:
                if self._sfx is None:
                    self._sfx = SoundFX(
                        self.cfg["global"].get("sound_volume", 1.0))
                self._sfx.music_start()
            except Exception:
                pass

    def _end_duck_hunt(self):
        self._duck_game = None
        if self._sfx is not None:
            # Full reset of the cat's sound engine on exit: stop everything,
            # then destroy the engine (threads + all open devices) and drop it.
            # A fresh engine is lazily rebuilt on the next sound, so nothing
            # from the minigame — least of all the music — can survive Esc.
            try:
                self._sfx.silence_all()
                self._sfx.shutdown()
            except Exception:
                pass
            self._sfx = None
        c = self.primary()
        c.duck_gunner = False
        c.duck_super = False
        c._set_aura_pad(0)                          # restore normal window
        try:
            c._parachute_to_ground()
        except Exception:
            pass
        # Owner's call: leaving the minigame restarts the WHOLE cat, not just
        # its sound engine. Everything above is belt; this is braces. When the
        # process exits, the OS closes every MCI device it ever opened, so
        # there is no bug, race or stray thread by which the Duck Hunt
        # soundtrack can possibly outlive Esc. The cat blinks and comes back.
        QTimer.singleShot(300, self._restart)

    def _end_guide(self, walk_home=True, quiet=False):
        """Close the guided-tour session (glowy eyes off, cat back home)."""
        if not self.guide_active and self._guide_task is None:
            return
        self.guide_active = False
        self._guide_task = None
        self._guide_done = []
        self.ai_busy = False             # in case Esc landed mid-request
        gg = getattr(self, "_guide_glow", None)
        if gg is not None:
            gg.hide()                    # highlight off with the tour
        if not quiet:
            self.say_primary("tour's over! 🐾", 3)
        if walk_home:
            try:
                c = self.primary()
                if c.perch_hwnd is None and not c.peeking:
                    # float down under the parachute for a cute exit (it
                    # only actually deploys if the cat is up high; otherwise
                    # it just walks down)
                    c._parachute_to_ground()
            except Exception:
                pass

    def _guide_zoom_refine(self, label, box, _json, clean, think_budget=128):
        """Second-pass localization: crop the region around the first box,
        zoom in, and re-ask (ungrounded, image-only) for a tight box in the
        crop. Returns refined (nx, ny) normalized to the FULL image, or
        None to keep the first-pass center. Runs on the worker thread —
        QImage ops are thread-safe."""
        img = getattr(self, "_guide_img", None)
        if img is None or img.isNull():
            return None
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        W, H = img.width(), img.height()
        bt, bl, bb, br = box
        # box → pixels, expand to ~3x with a floor so tiny boxes get context
        x0, x1 = bl / 1000.0 * W, br / 1000.0 * W
        y0, y1 = bt / 1000.0 * H, bb / 1000.0 * H
        bw, bh = max(20.0, x1 - x0), max(16.0, y1 - y0)
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        rw = min(W, max(bw * 3.0, 260.0))
        rh = min(H, max(bh * 3.0, 200.0))
        rx = max(0, min(int(cx - rw / 2), W - int(rw)))
        ry = max(0, min(int(cy - rh / 2), H - int(rh)))
        rw, rh = int(rw), int(rh)
        crop = img.copy(rx, ry, rw, rh)
        if crop.width() < 640:                    # zoom small crops up
            crop = crop.scaledToWidth(640, Qt.SmoothTransformation)
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.WriteOnly)
        crop.save(buf, "JPEG", 90)
        buf.close()
        import base64
        b64 = base64.b64encode(bytes(ba)).decode()
        persona2 = (
            "This is a zoomed-in crop of a screenshot. Locate the element "
            f"described as: {label!r}. Respond with ONLY minified JSON: "
            '{"found":true,"box":[112,204,146,318]} where box is the TIGHT '
            "bounding box [top,left,bottom,right], each an INTEGER "
            "normalized 0-1000 of THIS image's height/width. If it isn't "
            'in this crop, reply {"found":false}.')
        contents2 = [{"role": "user", "parts": [
            {"inline_data": {"mime_type": "image/jpeg", "data": b64}}]}]
        raw = clean(self._gemini_call(contents2, persona2,
                                      ground_with_image=False,
                                      max_tokens=768, think=think_budget))
        d2 = _json.loads(raw)
        if not d2.get("found"):
            return None
        zt, zl, zb, zr = [float(v) for v in d2.get("box")]
        czx = (zl + zr) / 2.0 / 1000.0            # crop-relative 0..1
        czy = (zt + zb) / 2.0 / 1000.0
        fx = (rx + czx * rw) / W * 1000.0         # back to full-image 0-1000
        fy = (ry + czy * rh) / H * 1000.0
        # distrust a refinement that jumped outside the crop region
        if not (0 <= fx <= 1000 and 0 <= fy <= 1000):
            return None
        return fx, fy

    def _guide_step_run(self, task, first):
        """One step of the guided tour: screenshot → Gemini locates the next
        UI element → the cat walks there and points. Worker-threaded."""
        import threading, json as _json
        p = self.primary()
        if self.ai_busy:
            p.say("one sec… 🤔", 2)
            return
        think_budget, do_zoom, do_ground, shot_w = self.guide_profile()
        shot, geom = self._grab_screen_for_guide(maxw=shot_w)
        if not shot:
            p.say("I couldn't grab the screen 😿", 4)
            return
        self.ai_busy = True
        self.guide_active = True
        self._guide_task = task
        p.say("let me look… 👀" if first else "checking what's next… 👀", 8)
        step_no = len(self._guide_done) + 1
        done_txt = ("Steps ALREADY completed by the user: "
                    + "; ".join(f"{i+1}) {d}"
                                for i, d in enumerate(self._guide_done))
                    if self._guide_done else "This is the FIRST step.")
        persona = (
            "You are an on-screen guide inside a desktop-pet app. The user "
            "asked how to do something in the app shown in the screenshot. "
            "Figure out the ACTUAL correct way to do it using what you know "
            "and Google Search when useful — do NOT guess from the "
            "screenshot alone. Then find the SINGLE next UI element the "
            "user must interact with, and locate it PRECISELY in the "
            "screenshot. Respond with ONLY minified JSON, no markdown, no "
            "code fences, exactly this shape: "
            '{"found":true,"box":[100,200,140,320],"label":"element name",'
            '"say":"short friendly instruction","last":false,"done":false}'
            " . box is the TIGHT bounding box of just that ONE element (not "
            "its whole row, toolbar or panel), in the order top, left, "
            "bottom, right, each normalized 0-1000 of the image height (y) "
            "and width (x). box MUST contain four plain INTEGERS like "
            "[112,204,146,318] — NEVER letters or placeholder words. Hug "
            "the element's real edges — a small button gives a small box. "
            "Keep 'say' under 22 "
            "words and make it match how the app actually works. Set "
            "\"last\":true when THIS element is the FINAL step that "
            "completes the whole task (a simple one-click task is last:true "
            "on the very first step) — do NOT set last:true if the user "
            "will still need another step after this one. Set done=true "
            "(and make 'say' a short wrap-up) only when the task is ALREADY "
            "fully complete in the screenshot with nothing left to point "
            "at. Set found=false if the needed element isn't on screen yet "
            "(then 'say' explains what to open or click first to get "
            "there).")
        contents = [{"role": "user", "parts": [
            {"text": f"Task: {task}\nStep number: {step_no}\n{done_txt}"},
            {"inline_data": {"mime_type": "image/jpeg", "data": shot}}]}]

        def ui(fn):
            self._call_bridge.call.emit(fn)

        def work():
            try:
                def clean(raw):
                    raw = raw.strip()
                    if raw.startswith("```"):
                        raw = raw.strip("`")
                        if raw.lower().startswith("json"):
                            raw = raw[4:]
                    raw = raw.strip()
                    if not raw.startswith("{"):
                        # grounding can prepend/append citation text — pull
                        # out the JSON object itself
                        i, j = raw.find("{"), raw.rfind("}")
                        if i != -1 and j != -1 and j > i:
                            raw = raw[i:j + 1]
                    return raw

                raw = clean(self._gemini_call(contents, persona,
                                              ground_with_image=(first
                                                                 and do_ground),
                                              max_tokens=1024,
                                              think=think_budget))
                try:
                    d = _json.loads(raw)
                except Exception:
                    # salvage 1: quote bare words (e.g. a literal
                    # [ymin,xmin,...] the model echoed) so it parses, then
                    # the box logic falls back gracefully
                    try:
                        fixed = re.sub(
                            r'(?<=[\[,:])\s*'
                            r'(?!true\b|false\b|null\b)'
                            r'([A-Za-z_][A-Za-z_0-9]*)'
                            r'\s*(?=[,\]\}])', r'"\1"', raw)
                        d = _json.loads(fixed)
                    except Exception:
                        # salvage 2: one UNGROUNDED retry — grounded replies
                        # can carry citation markup that corrupts JSON, the
                        # plain image-only call returns much cleaner JSON
                        retry = contents + [
                            {"role": "model", "parts": [{"text": raw[:500]}]},
                            {"role": "user", "parts": [{"text":
                                "That was INVALID JSON. Reply again with "
                                "ONLY valid minified JSON in the exact "
                                "shape requested. box must be four plain "
                                "integers like [112,204,146,318] — no "
                                "letters, no placeholder words, no "
                                "comments."}]}]
                        raw = clean(self._gemini_call(
                            retry, persona, ground_with_image=False,
                            max_tokens=1024, think=think_budget))
                        try:
                            d = _json.loads(raw)
                        except Exception as je:
                            # keep a snippet so the error actually tells us
                            # what the model sent
                            raise RuntimeError(
                                f"{je} — reply began: {raw[:80]!r}") from None

                # coordinate extraction + accuracy passes happen HERE in the
                # worker (network calls must stay off the UI thread)
                nx = ny = None
                hedge = False
                if d.get("found") and not d.get("done"):
                    box = d.get("box")
                    try:
                        bt, bl, bb, br = [float(v) for v in box]
                        nx = (bl + br) / 2.0
                        ny = (bt + bb) / 2.0
                        area = max(0.0, (bb - bt)) * max(0.0, (br - bl)) / 1e6
                        if area > 0.40:
                            # boxed a whole panel, not the element — hedge
                            hedge = True
                        elif area < 0.0015 or not do_zoom:
                            # already a tiny, tight box (precise enough), or
                            # the speed profile skips zoom → keep first pass
                            pass
                        else:
                            # ZOOM PASS: crop around the box, re-ask on the
                            # zoomed crop for a precise fix. Any failure →
                            # keep the first-pass center.
                            try:
                                zoomed = self._guide_zoom_refine(
                                    str(d.get("label") or "the element"),
                                    (bt, bl, bb, br), _json, clean,
                                    think_budget)
                                if zoomed is not None:
                                    nx, ny = zoomed
                            except Exception:
                                pass
                    except Exception:              # fallback: a center point
                        try:
                            nx = float(d.get("x", 500))
                            ny = float(d.get("y", 500))
                        except Exception:
                            nx, ny = 500.0, 500.0
                            hedge = True
                    nx = max(0, min(1000, int(round(nx))))
                    ny = max(0, min(1000, int(round(ny))))

                def apply():
                    self.ai_busy = False
                    say = str(d.get("say") or "").strip()
                    if d.get("done"):
                        self.primary().say(
                            (say or "all done!") + " 🎉", 8)
                        self._end_guide(walk_home=True, quiet=True)
                        return
                    if not d.get("found"):
                        gg = getattr(self, "_guide_glow", None)
                        if gg is not None:
                            gg.hide()    # don't leave a stale highlight
                        self.primary().say(
                            say or "hmm, I can't spot it from here… 🤔", 8)
                        return
                    label = str(d.get("label") or "here").strip()
                    if hedge:
                        say = ("somewhere around here — " + say) if say \
                            else "somewhere around here!"
                    tx = geom.left() + nx * geom.width() // 1000
                    ty = geom.top() + ny * geom.height() // 1000
                    c = self.primary()
                    # stand BESIDE the target (whichever side has room), so
                    # the cat never covers the thing you need to click; the
                    # blue glow marks the exact spot instead.
                    gapx = c.width() // 2 + 40
                    if tx - geom.left() > geom.right() - tx:
                        wx = tx - gapx - c.width() // 2   # room on the left
                    else:
                        wx = tx + gapx - c.width() // 2   # room on the right
                    wx = max(geom.left(), min(wx, geom.right() - c.width()))
                    wy = max(geom.top(),
                             min(ty - c.height() // 2,
                                 geom.bottom() - c.height()))
                    if c.perch_hwnd is not None:
                        c._end_perch(go_home=False)
                    c.manual_peek = False
                    c._sync_float()
                    c._glide_to(QPoint(wx, wy), speed=800)
                    # soft power-eye-blue glow on the exact target
                    if getattr(self, "_guide_glow", None) is None:
                        self._guide_glow = GuideGlow()
                    self._guide_glow.show_at(tx, ty, secs=45.0)
                    self._guide_done.append(label)
                    if d.get("last"):
                        # final (or only) step — point it out, then wrap up
                        # on its own; no "next" needed.
                        c.say(f"here — {label}! {say} 👇  "
                              "that's the last step! 🎉", 11)
                        import threading as _th
                        _t = _th.Timer(
                            6.5, lambda: self._call_bridge.call.emit(
                                lambda: self._end_guide(walk_home=True,
                                                        quiet=True)))
                        _t.daemon = True
                        _t.start()
                    else:
                        c.say(f"here — {label}! {say} 👇  "
                              "(say 'next' when done)", 12)
                ui(apply)
            except Exception as e:
                msg = str(e)[:140]

                def fail():
                    self.ai_busy = False
                    # end the session so the power-eyes and glow switch off
                    # instead of glowing forever at a dead tour
                    self._end_guide(walk_home=False, quiet=True)
                    if "429" in msg:
                        self.primary().say(
                            "Google says I'm thinking too fast 😅 — wait "
                            "a few seconds and ask me again!", 8)
                    else:
                        self.primary().say(
                            f"my guide-brain glitched… ({msg}) — "
                            "ask me again to retry!", 8)
                ui(fail)
        threading.Thread(target=work, daemon=True).start()

    def set_gemini_key(self):
        cur = self.cfg["global"].get("gemini_key", "")
        key, ok = QInputDialog.getText(
            None, "Gemini API key",
            "Paste your Google Gemini API key\n"
            "(free at aistudio.google.com — stored only on this PC):",
            QLineEdit.Password, cur)
        if not ok:
            return
        self.cfg["global"]["gemini_key"] = key.strip()
        save_config(self.cfg)
        self.say_primary("brain installed! 🧠 Ctrl+Space to ask me"
                         if key.strip() else "API key removed", 4)

    @staticmethod
    def _gemini_parse(data):
        parts = data["candidates"][0]["content"]["parts"]
        text = " ".join(p.get("text", "") for p in parts).strip()
        if not text:
            raise RuntimeError("empty answer")
        return text

    def _gemini_call(self, contents, persona, ground_with_image=False,
                     max_tokens=400, think=None):
        import urllib.request
        import urllib.error
        key = self.cfg["global"].get("gemini_key", "").strip()
        models = []
        if getattr(self, "_gemini_model", None):
            models.append(self._gemini_model)
        # Current Gemini lineup (as of mid-2026). Gemini 1.5 and 2.0 are shut
        # down (they 404), so they're gone. Ordered fast→fallback; the
        # "-latest" aliases auto-track Google's current pick so this list
        # keeps working as models roll over (2.5-flash retires Oct 2026).
        for m in ("gemini-flash-latest",       # → current GA flash (3.5)
                  "gemini-3.5-flash",
                  "gemini-3.1-flash-lite",
                  "gemini-flash-lite-latest",
                  "gemini-2.5-flash",           # still live today; older
                  "gemini-2.5-flash-lite"):
            if m not in models:
                models.append(m)
        has_image = any("inline_data" in pt
                        for msg in contents for pt in msg.get("parts", []))
        # current models (3.x + -latest aliases) CAN combine google_search
        # grounding with an image; older ones can't. When ground_with_image
        # is set we still try grounded first, then fall back to image-only if
        # a given model rejects the combo.
        want_ground = (not has_image) or ground_with_image

        def make_body(model, grounded, use_think):
            b = {
                "contents": contents,
                "systemInstruction": {"parts": [{"text": persona}]},
                "generationConfig": {"maxOutputTokens": max_tokens,
                                     "temperature": 0.8},
            }
            if use_think and think is not None:
                # cap the model's internal reasoning to `think` tokens (0
                # disables thinking entirely for max speed). Thinking counts
                # as output tokens, so unbounded reasoning is slow + quota-
                # hungry. If a model 400s on the cap the caller retries it
                # uncapped.
                if model.startswith("gemini-2.5"):
                    b["generationConfig"]["thinkingConfig"] = {
                        "thinkingBudget": think}
                else:                     # 3.x and the -latest aliases
                    tc = {"thinkingBudget": think}
                    if think == 0:
                        tc["thinkingLevel"] = "none"
                    else:
                        tc["thinkingLevel"] = "low" if think <= 256 \
                            else "medium"
                    b["generationConfig"]["thinkingConfig"] = tc
            if grounded:
                # live Google Search. All current models (3.x, 2.5, and the
                # -latest aliases) use the new google_search tool; only the
                # long-gone 1.x used google_search_retrieval.
                if model.startswith("gemini-1"):
                    b["tools"] = [{"google_search_retrieval": {}}]
                else:
                    b["tools"] = [{"google_search": {}}]
            return json.dumps(b).encode()

        import time as _time
        last = "no reply"
        transient = False
        saw_429 = False
        # Try the whole model list up to 3 times — a 404/503 from Google is
        # often transient (endpoint hiccup, alias rolling over), so a short
        # wait and a fresh pass usually succeeds.
        for attempt in range(3):
            transient = False
            for m in models:
                url = ("https://generativelanguage.googleapis.com/v1beta/"
                       f"models/{m}:generateContent?key={key}")
                # grounded first (web + knowledge), then a raw fallback;
                # the thinking cap is dropped ONLY if a model 400s on it
                capping = think is not None      # 0 is a valid cap (disable)
                gseq = (True, False) if want_ground else (False,)
                variants = []
                for gr in gseq:
                    if capping:
                        variants.append((gr, True))
                    variants.append((gr, False))
                skip_no_think = capping
                for grounded, use_think in variants:
                    if skip_no_think and capping and not use_think:
                        continue          # only reached via a 400 below
                    body = make_body(m, grounded, use_think)
                    req = urllib.request.Request(
                        url, data=body,
                        headers={"Content-Type": "application/json"})
                    try:
                        with urllib.request.urlopen(req, timeout=35) as r:
                            self._gemini_model = m   # worked → prefer it next
                            return self._gemini_parse(
                                json.loads(r.read().decode()))
                    except urllib.error.HTTPError as e:
                        last = f"HTTP {e.code}"
                        if e.code in (401, 403):
                            raise RuntimeError(
                                "the API key was rejected") from None
                        if e.code == 400:
                            if use_think:
                                # this model rejects the thinking cap —
                                # allow its no-think variants
                                skip_no_think = False
                                continue
                            if grounded:
                                continue  # won't ground: retry raw
                        if e.code == 429:
                            saw_429 = True
                        if e.code in (404, 429, 500, 502, 503, 504):
                            transient = True   # worth another pass
                        break             # try the NEXT model
                    except Exception as ex:
                        last = str(ex)[:60]
                        transient = True
                        break
                # a cached preferred model that keeps failing: stop trusting it
                if getattr(self, "_gemini_model", None) == m:
                    self._gemini_model = None
            if not transient:
                break                     # a real error (not transient): stop
            if saw_429 and attempt >= 1:
                break                     # rate-limited: don't grind 3 passes
            _time.sleep(3.0 if saw_429 else 1.2 * (attempt + 1))
        raise RuntimeError(last)

    _SCREEN_HINTS = re.compile(
        r"\bthis\b|\bscreen\b|\bhere\b|on (my|the) (screen|display)|"
        r"\bshown?\b|\bshowing\b|what('?s| is) (this|on|that)|"
        r"is (this|that) (true|real|correct|right|fake)|"
        r"read (this|it|my)|look at|\bselected\b|\bhighlighted\b|"
        r"\babove\b|\bbelow\b|\bpage\b|translate (this|it)", re.I)

    def _wants_screen(self, q):
        return bool(self._SCREEN_HINTS.search(q))

    _GUIDE_HINTS = re.compile(
        r"how (do|can|would|to|d) i\b|how do you\b|how to\b|"
        r"\bwhere('?s| is| do| can| are)\b|\bwhere'?s\b|"
        r"show me (how|where)|walk me through|guide me\b|"
        r"help me (find|do|make|set|create|add|change|enable|turn|open|get)|"
        r"which (button|menu|option|setting|tab|icon)|"
        r"\bfind the\b|how would i\b|steps to\b|"
        r"i (want|need) to\b.*\?|can you (show|guide|walk)", re.I)

    def _is_guide_request(self, q):
        """True for genuine 'how do I / where is …' help questions — NOT for
        greetings, thanks, or plain chit-chat (those answer normally so guide
        mode doesn't screenshot the screen for a 'hi')."""
        q = q.strip()
        if len(q) < 5:                     # 'hi', 'hey', 'yo' → chat
            return False
        return bool(self._GUIDE_HINTS.search(q))

    def _grab_screen_b64(self):
        """Fast full-screen JPEG as base64, via Qt. None on failure."""
        try:
            from PySide6.QtCore import QBuffer, QByteArray, QIODevice
            scr = (self.primary().screen()
                   or QGuiApplication.primaryScreen())
            pm = scr.grabWindow(0)
            # downscale big screens so the upload stays fast
            maxw = 1280
            if pm.width() > maxw:
                pm = pm.scaledToWidth(maxw, Qt.SmoothTransformation)
            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(QIODevice.WriteOnly)
            pm.save(buf, "JPEG", 72)
            buf.close()
            import base64
            return base64.b64encode(bytes(ba)).decode()
        except Exception:
            return None

    def ask_ai(self, question):
        import threading
        p = self.primary()
        # 🧭 guide mode: "how do I…" questions become guided tours; 'next'
        # advances, 'stop'/'done'/'cancel' ends. Greetings and plain chit-chat
        # fall through to normal chat instead of screenshotting the screen.
        if self.cfg["global"].get("guide_mode", False) \
                and self.cfg["global"].get("screen_vision", False):
            q = question.strip().lower().rstrip(".!?")
            if self.guide_active and q in ("stop", "cancel", "done",
                                           "end", "quit", "exit"):
                self._end_guide(walk_home=True)
                return
            if self.ai_busy and (self.guide_active
                                 or self._is_guide_request(question)):
                p.say("one sec, still working on this step… 🤔", 2)
                return
            if self.guide_active and q in ("next", "next step", "ok",
                                           "okay", "continue", "go on",
                                           "what's next", "whats next"):
                self._guide_step_run(self._guide_task, first=False)
                return
            if self._is_guide_request(question):
                self._guide_done = []
                self._guide_step_run(question, first=True)
                return
            # not a how-to — let it answer normally (no screenshot)
        if self.ai_busy:
            p.say("one sec, still thinking… 🤔", 2)
            return
        name = (p.ccfg.get("name") or "the cat").strip()
        persona = (
            f"You are {name}, a tiny pixel-art desktop pet cat living at "
            f"the bottom of the user's screen. Your name is {name} and you "
            "know it. Be helpful, warm and a little playful, like a clever "
            "cat. You CAN look things up on Google in real time, so you "
            "can answer questions about current events, live scores, "
            "weather and today's news — just do it, never say you can't "
            "reach the internet. Keep answers under 70 words unless the "
            "question clearly needs more. Plain text only: no markdown, "
            "no lists, no asterisks.")
        shot = None
        if self.cfg["global"].get("screen_vision", False) \
                and self._wants_screen(question):
            shot = self._grab_screen_b64()
        user_parts = [{"text": question}]
        if shot:
            user_parts.append({"inline_data": {
                "mime_type": "image/jpeg", "data": shot}})
            p.say("looking at your screen… 👀", 8)
        else:
            p.say("hmm… 🤔", 8)
        self._ai_hist.append({"role": "user", "parts": user_parts})
        hist = list(self._ai_hist[-10:])
        self.ai_busy = True

        def ui(fn):
            self._call_bridge.call.emit(fn)

        def work():
            try:
                ans = self._gemini_call(hist, persona).strip()
                if len(ans) > 600:
                    # trim at a sentence end near the limit, not mid-word
                    cut = ans[:600]
                    for stop in (". ", "! ", "? "):
                        i = cut.rfind(stop)
                        if i > 400:
                            cut = cut[:i + 1]
                            break
                    ans = cut.rstrip() + ("…" if len(ans) > len(cut) else "")

                def done():
                    self.ai_busy = False
                    self._ai_hist.append(
                        {"role": "model", "parts": [{"text": ans}]})
                    del self._ai_hist[:-12]
                    for h in self._ai_hist[:-1]:
                        h["parts"] = [pt for pt in h["parts"]
                                      if "inline_data" not in pt] or \
                            [{"text": ""}]
                    self.primary().say(ans,
                                       min(30.0, max(7.0, len(ans) / 9)))
                ui(done)
            except Exception as e:
                msg = str(e)[:60]

                def fail():
                    self.ai_busy = False
                    if self._ai_hist:
                        self._ai_hist.pop()
                    self.primary().say(
                        f"my brain won't connect… 🔑 ({msg})", 6)
                ui(fail)
        threading.Thread(target=work, daemon=True).start()

    def custom_stretch(self):
        m = pick_minutes("Stretch reminder", "Remind me to stretch every:",
                         max(1, self.cfg["global"].get("stretch_minutes",
                                                       50) or 50))
        if m is not None and m > 0:
            self.set_stretch(m)

    def custom_pomodoro(self, kind):
        m = pick_minutes("Pomodoro",
                         "Focus for:" if kind == "focus" else "Break for:",
                         25 if kind == "focus" else 5)
        if m is not None and m > 0:
            self.start_pomodoro(m, kind)

    def add_reminder(self):
        t = self.pick_reminder_time()
        if t is None:
            return
        msg, ok = QInputDialog.getText(None, "Set a reminder",
                                       "What should I say?")
        if not ok or not msg.strip():
            return
        self.cfg["global"].setdefault("reminders", []).append([t, msg.strip()])
        save_config(self.cfg)
        mins = max(1, int((t - time.time()) / 60))
        self.say_primary(f"Okay! I'll meow in ~{mins} min", 3)

    @staticmethod
    def pick_reminder_time():
        """Reminder time with real spinners: at a clock time, or in a
        duration from now. Returns a unix timestamp or None."""
        from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel,
                                       QRadioButton, QTimeEdit, QVBoxLayout)
        from PySide6.QtCore import QTime
        dlg = QDialog()
        dlg.setWindowTitle("Set a reminder")
        lay = QVBoxLayout(dlg)
        r_at = QRadioButton("At this time:")
        r_at.setChecked(True)
        lay.addWidget(r_at)
        at = QTimeEdit()
        at.setDisplayFormat("HH:mm")
        at.setTime(QTime.currentTime().addSecs(3600))
        lay.addWidget(at)
        r_in = QRadioButton("Or in (from now):")
        lay.addWidget(r_in)
        dur = QTimeEdit()
        dur.setDisplayFormat("HH:mm")
        dur.setTime(QTime(0, 30))
        lay.addWidget(dur)
        at.timeChanged.connect(lambda _t: r_at.setChecked(True))
        dur.timeChanged.connect(lambda _t: r_in.setChecked(True))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.Accepted:
            return None
        now = time.time()
        if r_in.isChecked():
            q = dur.time()
            secs = q.hour() * 3600 + q.minute() * 60
            return now + max(60, secs)
        q = at.time()
        lt = time.localtime(now)
        target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                              q.hour(), q.minute(), 0,
                              lt.tm_wday, lt.tm_yday, -1))
        if target <= now:
            target += 86400                  # that time tomorrow
        return target

    def clear_reminders(self):
        self.cfg["global"]["reminders"] = []
        save_config(self.cfg)
        self.say_primary("Reminders cleared")

    def set_pinned(self):
        cur = self.cfg["global"].get("pinned", "")
        msg, ok = QInputDialog.getText(None, "Pin a note",
                                       "Note to keep above my head:", text=cur)
        if ok:
            self.cfg["global"]["pinned"] = msg.strip()
            save_config(self.cfg)

    def set_name(self):
        cur = self.cfg["global"].get("name", "")
        msg, ok = QInputDialog.getText(None, "Tell the cat your name",
                                       "What should I call you?", text=cur)
        if ok:
            self.cfg["global"]["name"] = msg.strip()
            save_config(self.cfg)
            if msg.strip():
                self.say_primary(f"nyang, {msg.strip()}! 🐾", 3)

    def toggle_chase(self):
        g = self.cfg["global"]
        g["chase_enabled"] = not g["chase_enabled"]
        save_config(self.cfg)
        self.say_primary("I'll chase your cursor!" if g["chase_enabled"]
                         else "Fine, no chasing.", 2.5)


# ------------------------------------------------------------------- cat -----

# ------------------------------------------------------------ settings window
def _block_list_dialog(mgr):
    """Block-list picker: pick from what's open now or popular sites, or
    type your own; remove with one click."""
    from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListWidget,
                                   QListWidgetItem, QPushButton, QLineEdit)
    g = mgr.cfg["global"]
    items = list(g.get("autoclose_list", []))
    d = QDialog()
    d.setWindowTitle(f"{APP_NAME} — block list")
    d.setStyleSheet(SettingsWindow.QSS + """
        QDialog { background: #141418; }
        QLineEdit { background: #1c1c22; color: #f2f2f6; border: 1px solid #3a3a46;
                    border-radius: 8px; padding: 6px 10px; font-size: 13px; }
        QPushButton#chip { padding: 5px 10px; border-radius: 12px; }""")
    d.resize(720, 520)
    outer = QVBoxLayout(d)
    head = QLabel("Pick what the cat should close. It flies over and swats it 🐾")
    head.setObjectName("sub")
    outer.addWidget(head)
    cols = QHBoxLayout()
    outer.addLayout(cols, 1)
    left = QVBoxLayout(); right = QVBoxLayout()
    cols.addLayout(left, 1); cols.addLayout(right, 1)

    l1 = QLabel("Open right now"); l1.setObjectName("group"); left.addWidget(l1)
    open_list = QListWidget(); left.addWidget(open_list, 1)
    refresh = QPushButton("↻ Refresh"); left.addWidget(refresh)
    l2 = QLabel("Popular sites"); l2.setObjectName("group"); left.addWidget(l2)
    chips = QHBoxLayout(); chips2 = QHBoxLayout()
    left.addLayout(chips); left.addLayout(chips2)

    l3 = QLabel("Blocked"); l3.setObjectName("group"); right.addWidget(l3)
    blk = QListWidget(); right.addWidget(blk, 1)
    rm = QPushButton("Remove selected"); right.addWidget(rm)
    row = QHBoxLayout(); right.addLayout(row)
    edit = QLineEdit(); edit.setPlaceholderText("or type: an app name, or words from a tab title")
    add = QPushButton("Add"); row.addWidget(edit, 1); row.addWidget(add)

    def show_blocked():
        blk.clear()
        for e in items:
            blk.addItem(e)

    def add_entry(e):
        e = (e or "").strip().lower()
        if e and e not in items:
            items.append(e)
            show_blocked()

    def fill_open():
        open_list.clear()
        things = []
        try:
            if platform.system() == "Windows":
                if getattr(mgr, "_ac", None) is None:
                    mgr._ac = WinCloser()
                things = mgr._ac.open_things()
        except Exception:
            things = []
        if not things:
            it = QListWidgetItem("(nothing found — type it on the right)")
            it.setFlags(Qt.NoItemFlags)
            open_list.addItem(it)
        for label, entry in things:
            it = QListWidgetItem(label + "   ＋")
            it.setData(Qt.UserRole, entry)
            open_list.addItem(it)

    for i, site in enumerate(("YouTube", "Instagram", "TikTok", "Reddit",
                              "X", "Facebook", "Netflix", "Twitch")):
        b = QPushButton(site); b.setObjectName("chip")
        b.clicked.connect(lambda _c=False, s_=site: add_entry(
            "x.com" if s_ == "X" else s_))
        (chips if i < 4 else chips2).addWidget(b)
    open_list.itemClicked.connect(
        lambda it: add_entry(it.data(Qt.UserRole)))
    refresh.clicked.connect(fill_open)
    add.clicked.connect(lambda: (add_entry(edit.text()), edit.clear()))
    edit.returnPressed.connect(lambda: (add_entry(edit.text()), edit.clear()))

    def remove_sel():
        for it in blk.selectedItems():
            if it.text() in items:
                items.remove(it.text())
        show_blocked()
    rm.clicked.connect(remove_sel)
    blk.itemDoubleClicked.connect(lambda it: (items.remove(it.text()), show_blocked()))

    btns = QHBoxLayout(); btns.addStretch(1)
    ok = QPushButton("Save"); cancel = QPushButton("Cancel")
    btns.addWidget(cancel); btns.addWidget(ok); outer.addLayout(btns)
    ok.clicked.connect(d.accept); cancel.clicked.connect(d.reject)
    fill_open(); show_blocked()
    if d.exec():
        return items
    return None


class SettingsWindow(QWidget):
    """Every option of the right-click menu as a normal window (opened from
    the menu, or by clicking the SondeR cat shortcut). It is built FROM the
    menu, so the two can never drift apart: each section is one of the
    menu's submenus, check marks become switches, choice lists become
    radio buttons and commands become buttons."""

    QSS = """
        QWidget#root { background: #141418; }
        QLabel { color: #e9e9ee; }
        QLabel#title { font-size: 20px; font-weight: 700; }
        QLabel#sub { color: #9a9aa8; }
        QLabel#group { color: #ffffff; font-weight: 700; font-size: 14px;
                       padding-top: 10px; }
        QListWidget { background: #1c1c22; color: #e9e9ee; border: none;
                      border-radius: 10px; padding: 6px; font-size: 14px;
                      outline: 0; }
        QListWidget::item { padding: 9px 10px; border-radius: 7px; }
        QListWidget::item:selected { background: #34343f; color: #ffffff; }
        QScrollArea, QWidget#page { background: transparent; border: none; }
        QCheckBox, QRadioButton { color: #e9e9ee; font-size: 13px;
                                  spacing: 8px; padding: 3px 0; }
        QCheckBox:disabled, QRadioButton:disabled { color: #6c6c78; }
        QCheckBox::indicator, QRadioButton::indicator {
            width: 14px; height: 14px; border: 2px solid #5c5c6a;
            background: #1c1c22; }
        QCheckBox::indicator { border-radius: 4px; }
        QRadioButton::indicator { border-radius: 9px; }
        QCheckBox::indicator:checked, QRadioButton::indicator:checked {
            background: #f0a048; border-color: #f0a048; }
        QPushButton { background: #2a2a33; color: #f2f2f6; border: 1px solid #3a3a46;
                      border-radius: 8px; padding: 7px 12px; text-align: left;
                      font-size: 13px; }
        QPushButton:hover { background: #343440; }
        QPushButton:disabled { color: #6c6c78; background: #202027; }
        QComboBox { background: #2a2a33; color: #f2f2f6; border: 1px solid #3a3a46;
                    border-radius: 8px; padding: 5px 10px; }
        QFrame#box { background: #1c1c22; border-radius: 10px; }
        QSlider { min-height: 22px; }
        QSlider::groove:horizontal { height: 6px; border-radius: 3px;
                                     background: #34343f; }
        QSlider::sub-page:horizontal { border-radius: 3px; background: #f0a048; }
        QSlider::handle:horizontal { width: 16px; height: 16px; margin: -5px 0;
                                     border-radius: 8px; background: #f2f2f6; }
    """

    def __init__(self, mgr):
        super().__init__()
        from PySide6.QtWidgets import (QHBoxLayout, QListWidget, QScrollArea,
                                       QLabel, QComboBox, QFrame)
        self.mgr = mgr
        self.setObjectName("root")
        self.setWindowTitle(f"{APP_NAME} settings")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(self.QSS)
        self.resize(760, 560)
        self._menu = None
        self._old_menus = []
        self._section = 0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(12)
        head = QHBoxLayout()
        self.pic = QLabel()
        self.pic.setFixedSize(64, 64)
        head.addWidget(self.pic)
        tbox = QVBoxLayout()
        t = QLabel(f"{APP_NAME} settings")
        t.setObjectName("title")
        st = QLabel(f"v{APP_VERSION} · build {APP_BUILD} · "
                    "everything from the right-click menu, in one place")
        st.setObjectName("sub")
        tbox.addWidget(t)
        tbox.addWidget(st)
        head.addLayout(tbox, 1)
        self.cat_pick = QComboBox()
        self.cat_pick.currentIndexChanged.connect(lambda _i: self.rebuild())
        head.addWidget(self.cat_pick)
        outer.addLayout(head)
        body = QHBoxLayout()
        body.setSpacing(14)
        self.nav = QListWidget()
        self.nav.setFixedWidth(210)
        self.nav.currentRowChanged.connect(self._show_section)
        # clicking the row that is already current must still open it
        self.nav.itemClicked.connect(self._nav_clicked)
        self.nav.setFocusPolicy(Qt.NoFocus)        # no white focus box
        body.addWidget(self.nav)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        body.addWidget(self.scroll, 1)
        outer.addLayout(body, 1)
        self._QLabel, self._QFrame = QLabel, QFrame
        self.rebuild()

    # -- which cat these settings are for (Customization/size are per cat)
    def _cat(self):
        i = self.cat_pick.currentIndex()
        cats = self.mgr.cats
        return cats[i] if 0 <= i < len(cats) else self.mgr.primary()

    def _fill_cat_pick(self):
        self.cat_pick.blockSignals(True)
        cur = max(0, self.cat_pick.currentIndex())
        self.cat_pick.clear()
        for i, c in enumerate(self.mgr.cats):
            nm = c.ccfg.get("name") or f"Cat {i + 1}"
            self.cat_pick.addItem(f"🐈 {nm}")
        self.cat_pick.setCurrentIndex(min(cur, len(self.mgr.cats) - 1))
        self.cat_pick.setVisible(len(self.mgr.cats) > 1)
        self.cat_pick.blockSignals(False)

    def _fill_pic(self, cat):
        from PySide6.QtGui import QPixmap
        try:
            # draw at the screen's real pixels (display scaling) so it's sharp
            dpr = max(1.0, float(self.devicePixelRatioF()))
            side = int(64 * dpr)
            if cat._new_art():
                img = CAT_ART.full("sit_a")          # one resize from full size
            else:
                img = cat._frame_image("sit_a", False)
            pm = QPixmap.fromImage(img.scaled(
                side, side, Qt.KeepAspectRatio,
                Qt.SmoothTransformation if cat._new_art()
                else Qt.FastTransformation))
            pm.setDevicePixelRatio(dpr)
            self.pic.setPixmap(pm)
        except Exception:
            pass

    @staticmethod
    def _clean(text):
        return text.replace("&", "").strip()

    def _nav_clicked(self, item):
        row = self.nav.row(item)
        if row == self._section and getattr(self, "_page_failed", False):
            self._show_section(row)              # retry a page that failed

    # The pages are drawn from a plain-Python SNAPSHOT of the menu, taken the
    # moment the menu is built. No menu item is held on to afterwards (on
    # Windows those could be gone by the time a page used them). A click
    # builds a fresh menu, finds the same item by its path and triggers it.
    def _snap(self, acts, path):
        out = []
        for a in acts:
            if a.isSeparator():
                out.append({"sep": True})
                continue
            if a.property("sc_slider") == "volume":
                out.append({"sep": False, "slider": "volume", "text": "",
                            "path": [], "checkable": False, "checked": False,
                            "enabled": True, "kids": None})
                continue
            text = self._clean(a.text())
            if not text and a.menu() is None:
                continue                         # other embedded widgets
            item = {"sep": False, "text": text, "path": path + [a.text()],
                    "checkable": a.isCheckable(), "checked": a.isChecked(),
                    "enabled": a.isEnabled(), "kids": None}
            if a.menu() is not None:
                item["kids"] = self._snap(a.menu().actions(), path + [a.text()])
            out.append(item)
        return out

    def _collect(self, cat):
        menu = cat.build_menu()
        try:
            sections = []
            general = []
            for a in menu.actions():
                if a.isSeparator():
                    continue
                if a.menu() is not None and not a.text().startswith("Updates"):
                    sections.append((self._clean(a.text()),
                                     self._snap(a.menu().actions(), [a.text()])))
                elif not a.text().startswith(("Quit", "Settings window")):
                    general.append(a)          # Updates shows inside General
            if general:
                sections.insert(0, ("General 🐾", self._snap(general, [])))
            return sections
        finally:
            menu.deleteLater()

    def rebuild(self):
        cat = self._cat()
        if cat is None:
            return
        self._fill_cat_pick()
        cat = self._cat()
        self._fill_pic(cat)
        self._sections = self._collect(cat)
        self.nav.blockSignals(True)
        self.nav.clear()
        for title, _items in self._sections:
            self.nav.addItem(title)
        self.nav.blockSignals(False)
        row = min(self._section, len(self._sections) - 1)
        self.nav.setCurrentRow(row)
        self._show_section(row)

    def _log_err(self, what):
        err = traceback.format_exc()
        for path in (ERROR_LOG, os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "settings_error.log")):
            try:
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] "
                             f"{what}\n{err}\n")
            except Exception:
                pass

    def _show_section(self, row):
        if row < 0 or row >= len(getattr(self, "_sections", [])):
            return
        self._section = row
        title, items = self._sections[row]
        try:
            self._build_page(title, items)
            self._page_failed = False
        except Exception:
            self._page_failed = True
            self._log_err(f"settings page {title!r}")
            page = QWidget()
            page.setObjectName("page")
            lay = QVBoxLayout(page)
            hl = self._QLabel(title)
            hl.setObjectName("title")
            lay.addWidget(hl)
            msg = self._QLabel("This page couldn't load. Use the right-click "
                               "menu for it for now (the error was saved).")
            msg.setObjectName("sub")
            msg.setWordWrap(True)
            lay.addWidget(msg)
            lay.addStretch(1)
            self.scroll.setWidget(page)

    def _build_page(self, title, items):
        page = QWidget()
        page.setObjectName("page")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 0, 8, 8)
        lay.setSpacing(4)
        hl = self._QLabel(title)
        hl.setObjectName("title")
        lay.addWidget(hl)
        self._add_items(lay, items)
        lay.addStretch(1)
        self.scroll.setWidget(page)

    def _fire(self, path):
        """Find the item again in a FRESH menu (by its path) and trigger it."""
        cat = self._cat()
        if cat is None:
            return
        menu = cat.build_menu()
        try:
            acts = menu.actions()
            hit = None
            for i, t in enumerate(path):
                hit = next((a for a in acts if a.text() == t), None)
                if hit is None:
                    break
                if i < len(path) - 1:
                    acts = hit.menu().actions() if hit.menu() else []
            if hit is not None:
                hit.trigger()
        except Exception:
            self._log_err(f"settings click {path!r}")
        finally:
            menu.deleteLater()
        QTimer.singleShot(200, self.rebuild)        # show the new state

    def _add_volume(self, lay):
        """Sound volume row: label, slider, percentage (0 = muted)."""
        from PySide6.QtWidgets import QHBoxLayout, QSlider

        class _Slider(QSlider):
            def wheelEvent(self, e):
                e.ignore()              # scrolling the page must not change it

        def shown(v):
            return f"{v}%" if v else "muted"

        row = QHBoxLayout()
        row.setContentsMargins(0, 6, 0, 6)
        row.setSpacing(10)
        row.addWidget(self._QLabel("Sound volume 🔈"))
        sl = _Slider(Qt.Horizontal)
        sl.setRange(0, 100)
        sl.setValue(round(self.mgr.cfg["global"].get("sound_volume", 1.0) * 100))
        num = self._QLabel(shown(sl.value()))
        num.setObjectName("sub")
        num.setFixedWidth(48)

        def changed(v):
            num.setText(shown(v))
            self.mgr.set_sound_volume(v / 100.0)
        sl.valueChanged.connect(changed)
        row.addWidget(sl, 1)
        row.addWidget(num)
        lay.addLayout(row)

    def _add_items(self, lay, items):
        from PySide6.QtWidgets import QCheckBox, QRadioButton, QPushButton
        checkable = [i for i in items if not i["sep"] and i["checkable"]
                     and i["kids"] is None]
        on = sum(i["checked"] for i in checkable)
        # a pick-one list (sizes, colours, timers…) vs independent switches
        as_radio = (len(checkable) >= 3 and on <= 1) or (len(checkable) == 2 and on == 1)
        for it in items:
            if it["sep"]:
                lay.addSpacing(6)
                continue
            if it.get("slider"):
                self._add_volume(lay)
                continue
            text = it["text"]
            if it["kids"] is not None:
                g = self._QLabel(text)
                g.setObjectName("group")
                lay.addWidget(g)
                box = self._QFrame()
                box.setObjectName("box")
                bl = QVBoxLayout(box)
                bl.setContentsMargins(12, 8, 12, 8)
                bl.setSpacing(2)
                self._add_items(bl, it["kids"])
                lay.addWidget(box)
                continue
            if it["checkable"]:
                w = QRadioButton(text) if as_radio else QCheckBox(text)
                w.setChecked(it["checked"])
                w.setAutoExclusive(False)
                w.setEnabled(it["enabled"])
                w.clicked.connect(lambda _c=False, p=it["path"]: self._fire(p))
            elif not it["enabled"]:
                w = self._QLabel(text)
                w.setObjectName("sub")
            else:
                w = QPushButton(text)
                w.clicked.connect(lambda _c=False, p=it["path"]: self._fire(p))
            lay.addWidget(w)


class CatWindow(QWidget):
    def __init__(self, mgr, index):
        super().__init__()
        self.mgr = mgr
        self.index = index
        self.scale = int(self.ccfg.get("scale", 6))
        self.grow = 1.0
        self.mochi = 1.0

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setWindowTitle(APP_NAME)
        self._frame_cache = {}
        self._resize_to_sprite()

        # animation / state
        self.state = IDLE
        self.flip = False
        self.blink_until = 0.0
        self.yawn_until = 0.0
        self.groom_until = 0.0
        self.next_groom = time.time() + random.uniform(25, 70)
        self.next_blink = time.time() + random.uniform(2, 6)
        self.sleep_at = time.time() + self.gcfg["sleep_seconds"]
        self.zzz, self.hearts, self.steam = [], [], []
        self.notes = []
        self.next_note = 0.0
        self.pet_accum = 0.0
        self.last_pet_heart = 0.0
        self._pet_started = 0.0          # when the current petting began
        self._pet_last_move = 0.0        # last head-wiggle (session gap check)
        self._petting_until = 0.0       # purr keeps going until this time
        self._purring = False           # is the pet-purr currently playing
        self._sleep_purring = False      # is the sleep-purr currently playing
        self._last_sleep_purr = 0.0
        self.bubble_text = ""
        self.bubble_until = 0.0
        self.bubble_color = None
        self.jump_until = 0.0
        self.startle_cooldown = 0.0
        self.startle_until = 0.0         # showing the startled pose
        self.knead_hyst = False
        self.last_overheat_say = 0.0
        self.last_scroll_say = 0.0
        self.next_zzz = 0.0
        self.next_think_bubble = 0.0

        # dragging / wobble
        self.dragging = False
        self.duck_gunner = False        # easter-egg: holding a gun, angry
        self._jet = False               # flying with the jetpack (gravity)
        self._grav_fall = False         # dropped mid-air: falling
        QTimer.singleShot(1800, self._settle_by_gravity)   # start-up in the air
        self.rps_watching = False       # 🪨📄✂️ parked beside the RPS panel
        self.cards_watching = False     # 🃏 dealing blackjack on the table
        self.duck_super = False         # 15-streak power-up: blue aura ⚡
        self._aura_pad = 0              # extra transparent margin for the
        #                                 SUPER CAT flame (0 = normal window)
        self.drag_offset = QPoint()
        self.mochi = 1.0
        self._drag_target_offset = QPoint()
        self._drag_prev_cursor = QPoint()
        self._drag_room = 0
        self._wig_dir = 0
        self._wig_times = deque(maxlen=12)
        self._wigv_dir = 0
        self._wigv_times = deque(maxlen=12)
        self._hide_wig_cd = 0.0
        self.glide_target = None
        self.perch_hwnd = None
        self.perch_offx = 0
        self.perch_pending = None
        self.perch_until = 0.0
        self.perch_home = None
        self.next_perch_try = time.time() + random.uniform(30, 90)
        self.next_corner_at = time.time() + random.uniform(60, 180)
        self._corner_until = 0.0         # sitting in the corner until this time
        self._corner_going = False       # currently walking to the corner
        self._corner_naps = False        # will doze off after standing
        self._perch_miss = 0
        self._perch_hist = deque(maxlen=40)
        self._shake_quiet_until = 0.0
        self._shake_strikes = 0
        self._falling = False
        self._parachute = False          # ☂ drifting down after a lost perch
        self._cover_miss = 0
        self.perch_asleep = False
        self.wobble = 0.0
        self._last_drag_x = 0
        self._last_drag_dir = 0

        # smooth movement (float position)
        self._fx = self._fy = 0.0
        self.chase_cooldown = time.time() + random.uniform(0, 3)
        self._guard_return_at = 0.0
        self.prev_cursor = QCursor.pos()
        self.prev_tick_t = time.time()
        self.cursor_speed = 0.0

        # peek
        self.manual_peek = False
        self._peek_x = None
        self.peeking = False
        self._peek_was_fs = False
        self._saved_pos = None
        self.grow = 1.0
        self._pre_grow = None

        # position: saved, or staggered along the bottom-right
        pos = self.ccfg.get("pos")
        geo = QGuiApplication.primaryScreen().availableGeometry()
        if pos and len(pos) == 2:
            self.move(int(pos[0]), int(pos[1]))
        else:
            self.move(geo.right() - self.width() - 80 - index * 140,
                      geo.bottom() - self.height() - 60)
        self._sync_float()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(TICK_MS)
        QTimer.singleShot(300 + index * 150, self._warm_cache)
        self.show()

    def _warm_cache(self):
        try:
            for name in sprites.FRAMES:
                self._frame_image(name, False)
            self._frame_image("type_a", False, hot=True)
            self._frame_image("type_b", False, hot=True)
        except Exception:
            pass

    # -------------------------------------------------------------- config --
    @property
    def ccfg(self):
        return self.mgr.cfg["cats"][self.index]

    @property
    def gcfg(self):
        return self.mgr.cfg["global"]

    # ------------------------------------------------------------ helpers ---
    def _sync_float(self):
        self._fx, self._fy = float(self.x()), float(self.y())

    # ---- new-style art: the cat lives in a fixed "art box" (see CatArt) --
    def _new_art(self):
        return (CAT_ART is not None
                and self.mgr.cfg["global"].get("art_style", "new") != "classic")

    def _art_k(self):
        """Screen px per art px (without the 'big' grow)."""
        return ART_K * self.scale

    def _box_size(self):
        """Width/height of the cat's box in screen px (without grow)."""
        if self._new_art():
            k = self._art_k()
            return ART_BOX_W * k, ART_BOX_H * k
        return sprites.GRID_W * self.scale, sprites.GRID_H * self.scale

    def _resize_to_sprite(self):
        self._frame_cache = {}
        self.side = max(14, 3 * self.scale)
        pad = getattr(self, "_aura_pad", 0)
        bw, bh = self._box_size()
        self.setFixedSize(int(bw * self.grow) + 2 * self.side + 2 * pad,
                          int(bh * self.grow) + TOP_MARGIN + pad)

    def cat_rect(self):
        pad = getattr(self, "_aura_pad", 0)
        bw, bh = self._box_size()
        return QRect(self.side + pad, TOP_MARGIN + pad,
                     int(bw * self.grow), int(bh * self.grow))

    def _set_aura_pad(self, px):
        """Grow (or shrink) a transparent margin around the window so the
        SUPER CAT flame has room to tower well above the cat without being
        clipped. The extra space is added to the top and both sides; the
        window is shifted up-left by the delta so the CAT itself stays put on
        screen — only the invisible margin changes. pad=0 restores the normal
        window exactly, so there's no effect outside SUPER CAT mode."""
        px = max(0, int(px))
        old = getattr(self, "_aura_pad", 0)
        if px == old:
            return
        delta = px - old
        pos = self.pos()
        self._aura_pad = px
        self._resize_to_sprite()
        self.move(pos.x() - delta, pos.y() - delta)
        self._sync_float()
        self.update()

    def _set_grow(self, big):
        f = 1.8 if big else 1.0
        if abs(self.grow - f) < 0.01:
            return
        old_w, old_h = self.width(), self.height()
        old_pos = self.pos()
        self.grow = f
        self._resize_to_sprite()
        # keep the cat's bottom-center anchored
        dx = (self.width() - old_w) // 2
        dy = self.height() - old_h
        self.move(old_pos.x() - dx, old_pos.y() - dy)
        self._sync_float()

    def palette(self):
        if self.ccfg.get("custom_body"):
            pal = custom_palette(self.ccfg["custom_body"])
        else:
            pal = sprites.PALETTES.get(self.ccfg["palette"],
                                       sprites.PALETTES["orange tabby"])
        eye = self.ccfg.get("eye_color")
        if eye:
            pal = dict(pal)
            pal["P"] = eye
        return pal

    def say(self, text, secs=3.0, color=None):
        if len(text) > 60:
            self.bubble_text = ""
            self.bubble_until = 0
            self.mgr.show_big_bubble(self, text, secs, color)
            self.update()
            return
        self.bubble_text = text
        self.bubble_until = time.time() + secs
        self.bubble_color = color
        self.update()

    def nameof(self):
        return self.gcfg.get("name", "")

    # -------------------------------------------------------------- menu ----
    # the right-click / tray menu shows only these; everything else lives in
    # the Settings window (which is still built from the full menu)
    _SHORT_MENU = ("Minigames", "Hide at the bottom", "Come back out",
                   "Deep sleep", "Guard mode", "Support the cat", "Updates",
                   "Settings window", "Quit")

    def build_short_menu(self):
        menu = self.build_menu()
        for a in list(menu.actions()):
            if not a.isSeparator() and not a.text().replace("&", "").startswith(
                    self._SHORT_MENU):
                menu.removeAction(a)
        prev_sep = True                            # tidy up the separators
        acts = menu.actions()
        for i, a in enumerate(acts):
            if a.isSeparator():
                if prev_sep or i == len(acts) - 1:
                    menu.removeAction(a)
                prev_sep = True
            else:
                prev_sep = False
        return menu

    def build_menu(self):
        menu = QMenu(self)
        mgr = self.mgr

        cust = menu.addMenu("Customization 🎨")
        style = cust.addMenu("Art style ✨")
        cur_style = ("new" if self._new_art() else "classic")
        for label, val in (("New style", "new"), ("Classic pixel cat", "classic")):
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(cur_style == val)
            act.triggered.connect(
                lambda _=False, v=val: mgr.set_art_style(v))
            style.addAction(act)
        classic_only = "  (classic look)" if self._new_art() else ""
        fur = cust.addMenu("Fur color" + classic_only)
        for name in sprites.PALETTES:
            if name in ("lilly", "jj", "mimi"):
                continue                     # they live under Themes
            act = QAction(name.title(), menu)
            act.setCheckable(True)
            act.setChecked(self.ccfg["palette"] == name
                           and not self.ccfg["custom_body"])
            act.triggered.connect(lambda _=False, n=name: self.set_palette(n))
            fur.addAction(act)
        pick = QAction("Custom color…", menu)
        pick.triggered.connect(self.pick_color)
        fur.addAction(pick)

        pat = cust.addMenu("Pattern" + classic_only)
        for name in sprites.PATTERNS:
            act = QAction(name.title(), menu)
            act.setCheckable(True)
            act.setChecked(self.ccfg["pattern"] == name)
            act.triggered.connect(lambda _=False, n=name: self.set_pattern(n))
            pat.addAction(act)

        eye = cust.addMenu("Eye color 👁" + classic_only)
        for label, hexv in (("Palette default", None),
                            ("Midnight", "#2c3138"),
                            ("Green", "#3c5240"),
                            ("Hazel", "#6a5a2e"),
                            ("Blue", "#3a5a7c"),
                            ("Amber", "#8a5a20"),
                            ("Pink", "#b06a7c")):
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(self.ccfg.get("eye_color") == hexv)
            act.triggered.connect(
                lambda _=False, h=hexv: self.set_eye_color(h))
            eye.addAction(act)
        ceye = QAction("Custom…", menu)
        ceye.triggered.connect(self.pick_eye_color)
        eye.addAction(ceye)
        if self._new_art():
            # the new-style art has no recolours yet: show that instead
            for sub in (fur, pat, eye):
                cust.removeAction(sub.menuAction())
            soon = QAction("Fur colors, patterns and eye colors: coming soon ✨",
                           menu)
            soon.setEnabled(False)
            cust.addAction(soon)

        size = cust.addMenu("Size")
        for s in (2, 3, 4, 5, 6, 8, 10):
            act = QAction(f"{s}×", menu)
            act.setCheckable(True)
            act.setChecked(self.scale == s)
            act.triggered.connect(lambda _=False, v=s: self.set_scale(v))
            size.addAction(act)

        cats = menu.addMenu("Cats")
        add = QAction("Add a cat 🐈", menu)
        add.triggered.connect(mgr.add_cat)
        cats.addAction(add)
        rem = QAction("Remove this cat", menu)
        rem.triggered.connect(lambda: mgr.remove_cat(self))
        cats.addAction(rem)
        thm = cats.addMenu("Themes ✨")
        lil = QAction("Lilly", menu)
        lil.setCheckable(True)
        lil.setChecked(self.ccfg["palette"] == "lilly")
        lil.triggered.connect(lambda _=False: self.set_palette("lilly"))
        thm.addAction(lil)
        jjt = QAction("JJ", menu)
        jjt.setCheckable(True)
        jjt.setChecked(self.ccfg["palette"] == "jj")
        jjt.triggered.connect(lambda _=False: self.set_palette("jj"))
        thm.addAction(jjt)
        mmt = QAction("Mimi", menu)
        mmt.setCheckable(True)
        mmt.setChecked(self.ccfg["palette"] == "mimi")
        mmt.triggered.connect(lambda _=False: self.set_palette("mimi"))
        thm.addAction(mmt)
        more = QAction("more coming…", menu)
        more.setEnabled(False)
        thm.addAction(more)
        if self._new_art():
            # themes are recolours of the classic cat: not drawn for the new
            # style yet
            cats.removeAction(thm.menuAction())
            tsoon = QAction("Themes (Lilly, JJ, Mimi): coming soon ✨", menu)
            tsoon.setEnabled(False)
            cats.addAction(tsoon)
        # Customization lives inside Cats (look + size are per cat anyway)
        menu.removeAction(cust.menuAction())
        first = cats.actions()[0] if cats.actions() else None
        cats.insertMenu(first, cust)
        cats.insertSeparator(first)


        remm = menu.addMenu("Focus 🎯")
        acl = QAction("Close apps & tabs on my block list 🚫", menu)
        acl.setCheckable(True)
        acl.setChecked(self.gcfg.get("autoclose", False))
        acl.triggered.connect(mgr.toggle_autoclose)
        remm.addAction(acl)
        acle = QAction("Edit the block list…", menu)
        acle.triggered.connect(mgr.edit_autoclose_list)
        remm.addAction(acle)
        nsh = QAction("No YouTube Shorts 📵", menu)
        nsh.setCheckable(True)
        nsh.setChecked(self.gcfg.get("no_shorts", True))
        nsh.triggered.connect(mgr.toggle_no_shorts)
        remm.addAction(nsh)
        remm.addSeparator()
        pomo = remm.addMenu("Pomodoro")
        for label, mins, kind in (("Focus 25 min", 25, "focus"),
                                  ("Focus 50 min", 50, "focus"),
                                  ("Break 5 min", 5, "break")):
            act = QAction(label, menu)
            act.triggered.connect(lambda _=False, m=mins, k=kind:
                                  mgr.start_pomodoro(m, k))
            pomo.addAction(act)
        pcus = QAction("Custom focus ⏱…", menu)
        pcus.triggered.connect(lambda _=False: mgr.custom_pomodoro("focus"))
        pomo.addAction(pcus)
        bcus = QAction("Custom break ⏱…", menu)
        bcus.triggered.connect(lambda _=False: mgr.custom_pomodoro("break"))
        pomo.addAction(bcus)
        for label, f, b in (("Loop 25 / 5", 25, 5), ("Loop 50 / 10", 50, 10)):
            act = QAction(label, menu)
            act.triggered.connect(lambda _=False, ff=f, bb=b:
                                  mgr.start_pomodoro(ff, "focus", loop=(ff, bb)))
            pomo.addAction(act)
        stop = QAction("Stop timer", menu)
        stop.triggered.connect(mgr.stop_pomodoro)
        pomo.addAction(stop)

        stretch = remm.addMenu("Stretch reminder")
        for label, mins in (("Every 30 min", 30), ("Every 50 min", 50),
                            ("Every 90 min", 90), ("Off", 0)):
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(self.gcfg["stretch_minutes"] == mins)
            act.triggered.connect(lambda _=False, m=mins: mgr.set_stretch(m))
            stretch.addAction(act)
        scus = QAction("Custom interval ⏱…", menu)
        scus.triggered.connect(mgr.custom_stretch)
        stretch.addAction(scus)

        mini = menu.addMenu("Minigames 🎮")
        dh = QAction("Duck Hunt 🦆", menu)
        dh.triggered.connect(lambda: mgr.start_minigame("duckhunt"))
        mini.addAction(dh)
        rps = QAction("Rock Paper Scissors ✊", menu)
        rps.triggered.connect(lambda: mgr.start_minigame("rps"))
        mini.addAction(rps)
        bj = QAction("Blackjack 🃏", menu)
        bj.triggered.connect(lambda: mgr.start_minigame("cards"))
        mini.addAction(bj)
        mini.addSeparator()
        soon = QAction("more coming soon…", menu)
        soon.setEnabled(False)
        mini.addAction(soon)

        beh = menu.addMenu("Behavior")
        # --- checkable toggles first ---
        grav = QAction("Gravity 🪐 (walks on the floor, jetpack up high)", menu)
        grav.setCheckable(True)
        grav.setChecked(self.gcfg.get("gravity", True))
        grav.triggered.connect(mgr.toggle_gravity)
        beh.addAction(grav)
        chase = QAction("Chase the cursor", menu)
        chase.setCheckable(True)
        chase.setChecked(self.gcfg["chase_enabled"])
        chase.triggered.connect(mgr.toggle_chase)
        beh.addAction(chase)
        laser = QAction("Hunt only laser wiggles (side-to-side)", menu)
        laser.setCheckable(True)
        laser.setChecked(self.gcfg.get("laser_only", True))
        laser.triggered.connect(mgr.toggle_laser)
        beh.addAction(laser)
        wigh = QAction("Hide when I wiggle at the bottom edge", menu)
        wigh.setCheckable(True)
        wigh.setChecked(self.gcfg.get("wiggle_hide", True))
        wigh.triggered.connect(mgr.toggle_wiggle_hide)
        beh.addAction(wigh)
        dnc = QAction("Headphones when sound plays 🎧", menu)
        dnc.setCheckable(True)
        dnc.setChecked(self.gcfg.get("dance_music", True))
        dnc.triggered.connect(mgr.toggle_dance_music)
        beh.addAction(dnc)
        dps = QAction("Dance + music notes 💃", menu)
        dps.setCheckable(True)
        dps.setChecked(self.gcfg.get("dance_on_sound", False))
        dps.triggered.connect(mgr.toggle_dance_on_sound)
        beh.addAction(dps)
        # volume slider (0–100%) as an embedded widget in the menu — the bar
        # starts right at the 🔈 icon and stretches across the full row
        from PySide6.QtWidgets import (QWidgetAction, QSlider, QWidget,
                                       QHBoxLayout, QLabel, QSizePolicy)
        vol_wrap = QWidget()
        vlay = QHBoxLayout(vol_wrap)
        vlay.setContentsMargins(10, 2, 14, 4)
        vlay.setSpacing(6)
        vlab = QLabel("🔈")
        vsl = QSlider(Qt.Horizontal)
        vsl.setMinimum(0)
        vsl.setMaximum(100)
        vsl.setValue(int(self.gcfg.get("sound_volume", 1.0) * 100))
        vsl.setMinimumWidth(200)
        vsl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        vsl.valueChanged.connect(lambda v: mgr.set_sound_volume(v / 100.0))
        vlay.addWidget(vlab)
        vlay.addWidget(vsl, 1)          # stretch factor 1 → fills the row
        vol_act = QWidgetAction(menu)
        vol_act.setDefaultWidget(vol_wrap)
        vol_act.setProperty("sc_slider", "volume")   # Settings draws its own
        beh.addAction(vol_act)
        auto = QAction("Auto-hide during fullscreen video", menu)
        auto.setCheckable(True)
        auto.setChecked(self.gcfg["auto_peek"])
        auto.triggered.connect(mgr.toggle_auto_peek)
        beh.addAction(auto)
        # --- sub-menus at the bottom ---
        beh.addSeparator()
        sens = beh.addMenu("Wiggle sensitivity")
        for label, key in (("High (easy to trigger)", "high"),
                           ("Medium", "medium"),
                           ("Low (deliberate wiggles only)", "low")):
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(self.gcfg.get("wiggle_sens", "medium") == key)
            act.triggered.connect(lambda _=False, k=key:
                                  mgr.set_wiggle_sens(k))
            sens.addAction(act)
        perchm = beh.addMenu("Sit on top of windows 🪟")
        cur_freq = self.gcfg.get("perch_freq", "instant")
        if not self.gcfg.get("window_perch", True):
            cur_freq = "off"
        for key, label in (("off", "Off"),
                           ("rarely", "Rarely"),
                           ("sometimes", "Sometimes"),
                           ("often", "Often"),
                           ("very", "Very often"),
                           ("instant", "Instant")):
            a = QAction(label, menu)
            a.setCheckable(True)
            a.setChecked(cur_freq == key)
            a.triggered.connect(
                lambda _=False, k=key: mgr.set_perch_freq(k))
            perchm.addAction(a)
        perchm.addSeparator()
        napm = perchm.addMenu("While perched 👀")
        cur_nap = self.gcfg.get("perch_nap_chance", 0.0)
        for chance, label in ((0.0, "Always watch"),
                              (0.3, "Mostly watch"),
                              (0.6, "Balanced"),
                              (0.9, "Mostly nap")):
            na = QAction(label, menu)
            na.setCheckable(True)
            na.setChecked(abs(cur_nap - chance) < 0.01)
            na.triggered.connect(
                lambda _=False, ch=chance: mgr.set_perch_nap(ch))
            napm.addAction(na)
        feed = QAction("Feeding bowls 🍽️", menu)
        feed.setCheckable(True)
        feed.setChecked(self.gcfg.get("feeding", False))
        feed.triggered.connect(mgr.toggle_feeding)
        beh.addAction(feed)
        cfm = beh.addMenu("Stand in a corner 🧍")
        cur_cf = self.gcfg.get("corner_freq", "sometimes")
        corner_on = self.gcfg.get("corner_stand", False)
        for key, label in (("never", "Never"),
                           ("rarely", "Rarely"),
                           ("sometimes", "Sometimes"),
                           ("often", "Often"),
                           ("very", "Very often")):
            a = QAction(label, menu)
            a.setCheckable(True)
            if key == "never":
                a.setChecked(not corner_on)
            else:
                a.setChecked(corner_on and cur_cf == key)
            a.triggered.connect(
                lambda _=False, k=key: mgr.set_corner_freq(k))
            cfm.addAction(a)
        agent = menu.addMenu("AI 🤖")
        pnm = (mgr.primary().ccfg.get("name") or "").strip()
        ask = QAction(f"Ask {pnm or 'me'} 💬 (Ctrl+Space)", menu)
        ask.triggered.connect(lambda _=False: mgr.open_ask_box())
        agent.addAction(ask)
        gkey = QAction("Set Gemini API key 🔑…", menu)
        gkey.triggered.connect(mgr.set_gemini_key)
        agent.addAction(gkey)
        sv = QAction("Let me check your screen 👀", menu)
        sv.setCheckable(True)
        sv.setChecked(self.gcfg.get("screen_vision", False))
        sv.triggered.connect(mgr.toggle_screen_vision)
        agent.addAction(sv)
        gm = QAction("Guide me on screen 🧭 (beta)", menu)
        gm.setCheckable(True)
        gm.setChecked(self.gcfg.get("guide_mode", False))
        gm.triggered.connect(mgr.toggle_guide_mode)
        agent.addAction(gm)
        gqm = agent.addMenu("Guide speed ⚡")
        cur_gq = self.gcfg.get("guide_quality", "fast")
        for key, label in (("fast", "Fast — snappy, less precise"),
                           ("balanced", "Balanced"),
                           ("accurate",
                            "Accurate — slower, tighter, checks the web")):
            a = QAction(label, menu)
            a.setCheckable(True)
            a.setChecked(cur_gq == key)
            a.triggered.connect(
                lambda _=False, k=key: mgr.set_guide_quality(k))
            gqm.addAction(a)
        nmai = QAction("Name this cat ✏️", menu)
        nmai.triggered.connect(self.rename_cat)
        agent.addAction(nmai)
        agent.addSeparator()
        info = QAction("How to hook up (see README)", menu)
        info.triggered.connect(self.show_agent_help)
        agent.addAction(info)

        msgs = remm.addMenu("Messages")
        rem = QAction("Set a reminder…", menu)
        rem.triggered.connect(mgr.add_reminder)
        msgs.addAction(rem)
        crem = QAction("Clear reminders", menu)
        crem.triggered.connect(mgr.clear_reminders)
        msgs.addAction(crem)
        pin = QAction("Pin a note above my head…", menu)
        pin.triggered.connect(mgr.set_pinned)
        msgs.addAction(pin)
        nm = QAction("Tell the cat your name…", menu)
        nm.triggered.connect(mgr.set_name)
        msgs.addAction(nm)

        tst = menu.addMenu("Test animations")
        for label, kind in (("Blink", "blink"),
                            ("Typing (kneading)", "knead"),
                            ("Overheat 🔥", "overheat"),
                            ("Paper scroll play 📜", "paper"),
                            ("Grooming 🐾", "groom"),
                            ("Yawn + sleep 💤", "sleep"),
                            ("Running", "run"),
                            ("Stretch", "stretch"),
                            ("Dangle (hanging)", "dangle"),
                            ("Peek pose", "peek"),
                            ("Dance 🎧", "dance")):
            act = QAction(label, menu)
            act.triggered.connect(
                lambda _=False, k=kind: mgr.start_anim_test(k))
            tst.addAction(act)
        wtest = QAction("Walk onto a window 🪟", menu)
        wtest.triggered.connect(
            lambda _=False: mgr.primary().try_perch(announce=True))
        tst.addAction(wtest)
        para = QAction("Parachute drop ☂️", menu)
        para.triggered.connect(lambda _=False: mgr.test_parachute())
        tst.addAction(para)

        hidden = self.gcfg.get("hide_mode", False)
        hid = QAction("Come back out 🫣" if hidden
                      else "Hide at the bottom 🫣", menu)
        hid.setCheckable(True)
        hid.setChecked(hidden)
        hid.triggered.connect(mgr.toggle_hide_mode)
        menu.addAction(hid)
        slp = QAction("Deep sleep 💤", menu)
        slp.setCheckable(True)
        slp.setChecked(self.gcfg.get("force_sleep", False))
        slp.triggered.connect(mgr.toggle_force_sleep)
        menu.addAction(slp)
        gmenu = menu.addMenu("Guard mode 🔦")
        guard = QAction("Guard mode 🔦", gmenu)
        guard.setCheckable(True)
        guard.setChecked(self.gcfg.get("guard_mode", False))
        guard.triggered.connect(mgr.toggle_guard_mode)
        gmenu.addAction(guard)
        gmenu.addSeparator()
        gtimer = gmenu.addMenu("Auto-off ⏱")
        cur_min = int(self.gcfg.get("guard_timer_min", 0) or 0)
        presets = [("No timer (manual)", 0), ("5 minutes", 5),
                   ("15 minutes", 15), ("30 minutes", 30),
                   ("1 hour", 60), ("2 hours", 120)]
        for label, m in presets:
            a = QAction(label, gtimer)
            a.setCheckable(True)
            a.setChecked(cur_min == m)
            a.triggered.connect(lambda _=False, mm=m: mgr.set_guard_timer(mm))
            gtimer.addAction(a)
        custom = QAction(
            f"Custom…{f'  ({cur_min} min)' if cur_min and cur_min not in [p[1] for p in presets] else ''}",
            gtimer)
        custom.triggered.connect(lambda _=False: mgr.pick_guard_timer())
        gtimer.addAction(custom)
        menu.addSeparator()
        donate = QAction("Support the cat 💛 (Ko-fi)", menu)
        donate.triggered.connect(lambda _=False: mgr.open_donate())
        menu.addAction(donate)

        upds = menu.addMenu("Updates ⤓")
        if IS_STORE_BUILD:
            managed = QAction("Updates managed by Microsoft Store 🛍️", menu)
            managed.setEnabled(False)
            upds.addAction(managed)
        else:
            unow = QAction("Check for updates now  (Ctrl+Shift+Alt+P)", menu)
            unow.triggered.connect(
                lambda _=False: mgr.check_updates(manual=True))
            upds.addAction(unow)
            aup = QAction("Install updates automatically", menu)
            aup.setCheckable(True)
            aup.setChecked(self.gcfg.get("auto_update", True))
            aup.triggered.connect(mgr.toggle_auto_update)
            upds.addAction(aup)
        rst = QAction("Restart the cat 🔄  (Ctrl+Shift+Alt+R)", menu)
        rst.triggered.connect(mgr._restart)
        upds.addAction(rst)
        upds.addSeparator()
        chan = " · Store" if IS_STORE_BUILD else ""
        uinf = QAction(
            f"Installed: v{APP_VERSION} · build {APP_BUILD}{chan}", menu)
        uinf.setEnabled(False)
        upds.addAction(uinf)

        sett = QAction("Settings window ⚙️", menu)
        sett.triggered.connect(lambda _=False: mgr.open_settings())
        menu.addAction(sett)
        quit_act = QAction("Quit", menu)
        quit_act.triggered.connect(QApplication.instance().quit)
        menu.addAction(quit_act)
        return menu

    @staticmethod
    def _write_agent(text):
        try:
            with open(AGENT_FILE, "w", encoding="utf-8") as f:
                f.write(text)
        except Exception:
            pass

    # --------------------------------------------------------- menu actions -
    def set_palette(self, name):
        self.ccfg["palette"] = name
        self.ccfg["custom_body"] = None
        if name in ("lilly", "jj", "mimi"):
            self.ccfg["pattern"] = name      # theme cats bring their pattern
        save_config(self.mgr.cfg)
        self._frame_cache = {}
        if self.index == 0:
            self.mgr._make_tray()
        self.say({"lilly": "Lilly! 🧡", "jj": "JJ! 💚",
                  "mimi": "Mimi! 💙"}.get(name, f"New fur: {name}!"))

    def set_pattern(self, name):
        self.ccfg["pattern"] = name
        save_config(self.mgr.cfg)
        self._frame_cache = {}
        if self.index == 0:
            self.mgr._make_tray()
        self.say(f"{name.title()} pattern!")

    def set_eye_color(self, hexv):
        self.ccfg["eye_color"] = hexv
        save_config(self.mgr.cfg)
        self._frame_cache = {}
        if self.index == 0:
            self.mgr._make_tray()
        self.say("new eyes! 👁" if hexv else "eyes back to normal")
        self.update()

    def pick_eye_color(self):
        col = QColorDialog.getColor(QColor(self.palette()["P"]), None,
                                    "Eye color")
        if col.isValid():
            self.set_eye_color(col.name())

    def pick_color(self):
        col = QColorDialog.getColor(QColor(self.palette()["B"]), None,
                                    "Pick a fur color")
        if col.isValid():
            self.ccfg["custom_body"] = col.name()
            save_config(self.mgr.cfg)
            self._frame_cache = {}
            if self.index == 0:
                self.mgr._make_tray()
            self.say("Fancy new fur!")

    def set_scale(self, s):
        self.scale = s
        self.ccfg["scale"] = s
        save_config(self.mgr.cfg)
        self._resize_to_sprite()
        self.update()

    def rename_cat(self):
        cur = self.ccfg.get("name", "")
        name, ok = QInputDialog.getText(
            None, "Name this cat", "This cat's name:", text=cur)
        if not ok:
            return
        name = name.strip()[:24]
        self.ccfg["name"] = name
        save_config(self.mgr.cfg)
        if self.index == 0:
            self.mgr._make_tray()
        self.say(f"I'm {name}! 🐾" if name else "no name, just cat 🐾", 3)

    def toggle_manual_peek(self):
        self.manual_peek = not self.manual_peek

    def show_about(self):
        QMessageBox.information(
            None, APP_NAME,
            f"Version {APP_VERSION}\n"
            "Pixel cats for your desktop.\n\n"
            "• Eyes follow your cursor; they chase fast moves\n"
            "• Kneading when you type; overheat when you type FAST\n"
            "• Paper play when you scroll; naps when idle\n"
            "• Pet their heads! Drag = mochi dangle; shake = wobble\n"
            "• Peek from the screen edge during fullscreen video\n"
            "• Stretch reminders, Pomodoro, AI-agent reactions\n"
            "• Add more cats from the right-click menu!")

    def show_agent_help(self):
        QMessageBox.information(
            None, "AI agent reactions",
            "The cats watch this file:\n\n  " + AGENT_FILE + "\n\n"
            'Write "working|Label" while an agent runs and "done|Label" when '
            "it finishes.\n\nEasiest ways:\n"
            "  • python sonder_agent.py run \"Codex\" -- codex <args>\n"
            "  • Claude Code hooks (snippet in README.md)\n"
            "  • Test it right now from this menu!")

    # ------------------------------------------------------------ main tick -
    def _art_chute_pad(self):
        """The new parachute pose is much taller than the cat: while it
        drifts down, grow a transparent margin on top (same trick as the
        SUPER CAT aura) so the canopy isn't cut off. The glide target is
        shifted with the window so the cat still lands where it should."""
        want = 0
        pose = None
        if (getattr(self, "_parachute", False) and self.glide_target is not None
                and not self.duck_gunner):
            pose = "parachute"
        elif (getattr(self, "_jet", False) and not self.duck_gunner
              and (self.glide_target is not None or self.state == CHASE)):
            pose = "jet_1"                         # the jetpack cat is tall
        if pose:
            f = CAT_ART.frames.get(pose)
            if f:
                k = self._art_k() * self.grow
                want = max(0, int(f["gy"] * k - (TOP_MARGIN + ART_GROUND * k)) + 8)
        have = getattr(self, "_chute_pad", 0)
        if want == have:
            return
        cur = getattr(self, "_aura_pad", 0)
        if cur not in (0, have):
            return                     # the pad belongs to something else
        self._set_aura_pad(want)
        if self.glide_target is not None:
            self.glide_target = self.glide_target - QPoint(want - cur, want - cur)
        self._chute_pad = want

    def tick(self):
        now = time.time()
        if self._new_art():
            self._art_chute_pad()
        elif getattr(self, "_chute_pad", 0):
            self._set_aura_pad(0)
            self._chute_pad = 0
        # stop the pet-purr ~5s after the last pet (or immediately if the
        # index-0 cat and sounds got turned off)
        if self._purring and (now > self._petting_until
                              or not _sounds_enabled(self.gcfg)):
            self._purring = False
            try:
                if self.mgr._sfx is not None:
                    self.mgr._sfx.stop_purr()
            except Exception:
                pass
        # stop the SLEEP purr the instant the cat wakes (leaves SLEEP) or if
        # sounds get turned off
        if getattr(self, "_sleep_purring", False) \
                and (self.state != SLEEP or not _sounds_enabled(self.gcfg)):
            self._sleep_purring = False
            try:
                if self.mgr._sfx is not None:
                    self.mgr._sfx.stop_purr()
            except Exception:
                pass
        bw = getattr(self.mgr, "_bubble_win", None)
        if bw is not None and bw.cat is self:
            bw.tick()
        ab = getattr(self.mgr, "_ask_box", None)
        if ab is not None and ab.cat is self:
            ab.follow_tick()
        dt = min(0.2, max(1e-3, now - self.prev_tick_t))
        self.prev_tick_t = now
        mgr = self.mgr
        inputs = mgr.inputs

        # --- cursor speed (global), wake from sleep ---
        cur = QCursor.pos()
        dist_moved = math.hypot(cur.x() - self.prev_cursor.x(),
                                cur.y() - self.prev_cursor.y())
        self.cursor_speed = 0.7 * self.cursor_speed + 0.3 * (dist_moved / dt)
        flips_req, amp = WIGGLE_SENS.get(
            self.gcfg.get("wiggle_sens", "medium"), (4, 20))
        dxc = cur.x() - self.prev_cursor.x()
        if abs(dxc) > amp:
            dirc = 1 if dxc > 0 else -1
            if dirc != self._wig_dir and self._wig_dir != 0:
                self._wig_times.append(now)
            self._wig_dir = dirc
        while self._wig_times and now - self._wig_times[0] > 1.5:
            self._wig_times.popleft()
        dyc = cur.y() - self.prev_cursor.y()
        if abs(dyc) > amp:
            dirv = 1 if dyc > 0 else -1
            if dirv != self._wigv_dir and self._wigv_dir != 0:
                # count a flip ONLY if it happens down in the bottom band —
                # otherwise ordinary up-down mouse work anywhere on screen
                # followed by a move toward the taskbar kept hiding the cat
                scr_v = QGuiApplication.screenAt(cur) \
                    or QGuiApplication.primaryScreen()
                if cur.y() > scr_v.geometry().bottom() - 90:
                    self._wigv_times.append(now)
            self._wigv_dir = dirv
        while self._wigv_times and now - self._wigv_times[0] > 1.5:
            self._wigv_times.popleft()
        # wiggle up-down near the bottom edge -> the cat goes to hide
        if self.gcfg.get("wiggle_hide", True) and not self.dragging \
                and not self.peeking and now > self._hide_wig_cd \
                and not self.gcfg.get("guard_mode", False) \
                and not mgr.guide_active:
            scr_c = QGuiApplication.screenAt(cur) \
                or QGuiApplication.primaryScreen()
            if (cur.y() > scr_c.geometry().bottom() - 90
                    and len(self._wigv_times) >= flips_req):
                self._wigv_times.clear()
                self._hide_wig_cd = now + 4.0
                self._peek_x = cur.x()          # hide where the wiggle was
                self.manual_peek = True
                self._log_event("hide: up-down wiggle at the bottom edge")

        if dist_moved > 2 or inputs.typing(1.2):
            # a corner nap is a DEEP sleep — only a touch (click/pet) wakes it,
            # not the cursor drifting past. Otherwise normal wake-on-activity.
            if not getattr(self, "_corner_naps", False):
                self.sleep_at = now + self.gcfg["sleep_seconds"]
                if self.state == SLEEP and not self.gcfg.get("force_sleep") \
                        and not self.perch_asleep:
                    self.state = IDLE
                    self.say("mrrp?", 1.5)
        self.prev_cursor = cur

        # --- particles ---
        for p in self.hearts + self.zzz + self.steam:
            p["y"] -= p["vy"] * dt * 25
            p["x"] += math.sin(now * 3 + p["seed"]) * 0.5
            p["life"] -= dt
        self.hearts = [p for p in self.hearts if p["life"] > 0]
        self.zzz = [p for p in self.zzz if p["life"] > 0]
        self.steam = [p for p in self.steam if p["life"] > 0]
        for p in self.notes:
            p["y"] -= p["vy"]
            p["x"] += math.sin(time.time() * 3 + p["seed"]) * 0.6
            p["life"] -= 0.016
        self.notes = [p for p in self.notes if p["life"] > 0]

        # --- drag: follow the cursor from the tick too, so the cat never
        #     falls behind even when mouse events are missed ---
        if self.dragging:
            # ease the grab point up to the paws so the cursor "holds" them
            d = self._drag_target_offset - self.drag_offset
            if d.manhattanLength() > 2:
                self.drag_offset += QPoint(int(d.x() * 0.35),
                                           int(d.y() * 0.35))
            curp = QCursor.pos()
            target = curp - self.drag_offset
            if target != self.pos():
                self.move(target)
                self._sync_float()
            # mochi: hangs slightly stretched, pulls longer with speed
            speed = (curp - self._drag_prev_cursor).manhattanLength()
            self._drag_prev_cursor = curp
            self._swing_step(curp.x())
            want = min(1.40, 1.06 + speed / 180.0)
            self.mochi += (want - self.mochi) * 0.30
            self.state = DRAG
            if self.perch_hwnd is not None or self.perch_pending is not None:
                self._end_perch(go_home=False)
            self.wobble *= 0.92
            self.update()
            return

        if self.glide_target is not None:
            self._glide_step(dt)
        self._perch_tick(now)

        # manual animation test (from the Test menu) overrides everything
        t = mgr.anim_test
        if t is not None:
            if now < t["until"]:
                kind = t["kind"]
                self.state = {"blink": IDLE, "groom": IDLE,
                              "dance": DANCE,
                              "knead": KNEAD, "overheat": OVERHEAT,
                              "sleep": SLEEP, "run": CHASE,
                              "stretch": STRETCH, "dangle": DRAG,
                              "peek": PEEK}.get(kind, IDLE)
                if kind == "blink":
                    self.blink_until = now + 0.4
                elif kind == "groom":
                    self.groom_until = t["until"]
                elif kind == "sleep":
                    if now > self.next_zzz and len(self.zzz) < 3:
                        self.next_zzz = now + 1.4
                        r = self.cat_rect()
                        self.zzz.append({"x": r.center().x() + 20,
                                         "y": r.top() + 10, "vy": 0.7,
                                         "life": 2.5,
                                         "seed": random.random() * 6})
                    # a soft sleepy purr now and then (~every 25–40s)
                    if _sounds_enabled(self.gcfg) \
                            and now - self._last_sleep_purr > \
                            random.uniform(25, 40):
                        self._last_sleep_purr = now
                        try:
                            if self.mgr._sfx is None:
                                self.mgr._sfx = SoundFX(
                                    self.mgr.cfg["global"].get(
                                        "sound_volume", 1.0))
                            self.mgr._sfx.purr_sleep()
                            self._sleep_purring = True
                        except Exception:
                            pass
                elif kind == "dance":
                    if now > self.next_note and len(self.notes) < 4:
                        self.next_note = now + random.uniform(0.5, 1.1)
                        r = self.cat_rect()
                        self.notes.append({
                            "x": r.center().x() + random.randint(-14, 22),
                            "y": r.top() + 4, "vy": 0.9, "life": 2.2,
                            "seed": random.random() * 6})
                elif kind == "overheat" and random.random() < 0.25:
                    r = self.cat_rect()
                    self.steam.append({
                        "x": r.left() + random.randint(20, r.width() - 20),
                        "y": r.top() + 6, "vy": 1.3, "life": 1.2,
                        "seed": random.random() * 6})
                self.wobble *= 0.92
                self.mochi += (1.0 - self.mochi) * 0.35
                self.update()
                return
            mgr.anim_test = None
            self.state = IDLE
            self.groom_until = 0
            if self.grow > 1.0:
                self._set_grow(False)

        # deep sleep: stays asleep no matter what, until toggled off —
        # but guard duty overrides it (a sleeping sentry is no sentry)
        if self.gcfg.get("force_sleep") \
                and not self.mgr.cfg["global"].get("guard_mode", False) \
                and not (getattr(self.mgr, "_ac_job", None) is not None
                         and self.index == 0):
            if now < self.startle_until + 0.6 and not self.dragging:
                # poked awake: stay jolted a moment, then doze straight off
                self.wobble *= 0.92
                self.update()
                return
            if self.peeking:
                self._unpeek(cancel=False)
            if self.state != SLEEP:
                self.yawn_until = now + 0.9
                self._log_event("sleep: Deep sleep is on")
            self.state = SLEEP
            if now > self.next_zzz and len(self.zzz) < 3:
                self.next_zzz = now + 1.4
                r = self.cat_rect()
                self.zzz.append({"x": r.center().x() + 20, "y": r.top() + 10,
                                 "vy": 0.7, "life": 2.5,
                                 "seed": random.random() * 6})
            self.wobble *= 0.92
            self.mochi += (1.0 - self.mochi) * 0.35
            self.update()
            return

        # committed window nap: only shake/close/maximize (or grabbing
        # the cat) can end it
        if self.perch_asleep and self.perch_hwnd is not None:
            if self.state != SLEEP:
                self.yawn_until = max(self.yawn_until, now + 0.9)
            self.state = SLEEP
            if now > self.next_zzz and len(self.zzz) < 3:
                self.next_zzz = now + 1.4
                r = self.cat_rect()
                self.zzz.append({"x": r.center().x() + 20, "y": r.top() + 10,
                                 "vy": 0.7, "life": 2.5,
                                 "seed": random.random() * 6})
            self.wobble *= 0.92
            self.mochi += (1.0 - self.mochi) * 0.35
            self.update()
            return

        want_peek = (self.manual_peek or mgr.fullscreen_active
                     or self.gcfg.get("hide_mode", False))
        if getattr(mgr, "_ac_job", None) is not None and self.index == 0:
            want_peek = False              # busy closing something
        if self.mgr.cfg["global"].get("guard_mode", False):
            want_peek = False              # on duty: no hiding/peeking
            self.sleep_at = now + self.gcfg["sleep_seconds"]  # never doze off
        # snappy to start (0.25s); once typing, hold the pose ~1s past the
        # last key. And while a key is physically HELD, stay typing the whole
        # time so the paw stays pressed on it until you let go.
        typing_now = (inputs.key_held()
                      or inputs.typing(1.0 if self.knead_hyst else 0.25))
        self.knead_hyst = typing_now
        overheat = (inputs.keys_per_sec() > 5.5 and typing_now)

        # --- startle ---
        d_cur = self._dist_to_cursor(cur)
        if (self.state == IDLE and d_cur < 130 and self.cursor_speed > 3200
                and now > self.startle_cooldown
                and not mgr.guide_active):
            self.startle_cooldown = now + 6
            self.startle_until = now + 0.9
            self._startle_t0 = now
            if not self._new_art():                # classic keeps its jolt
                self.jump_until = now + 0.7
                self.wobble = 10
            self.say("!!!", 1.2)

        # chase trigger (works from idle, thinking, AND while hidden)
        wiggling = len(self._wig_times) >= flips_req
        if self.gcfg.get("laser_only", True):
            chase_trigger = wiggling and d_cur > 120
        else:
            chase_trigger = self.cursor_speed > 900 and d_cur > 220
        start_chase = (self.gcfg["chase_enabled"] and chase_trigger
                       and now > self.chase_cooldown
                       and self.state in (IDLE, PEEK, THINK))

        # --- state selection (priority order) ---
        if getattr(self, "duck_gunner", False):
            # 🦆 DUCK HUNT LOCK: cat stays put in its corner, gun ready — no
            # wandering, sleeping, grooming, perching, chasing or hiding.
            self.groom_until = 0.0
            self.sleep_at = now + self.gcfg["sleep_seconds"]
            self.next_perch_try = now + 999
            self.next_corner_at = now + 999
            self._corner_until = 0.0
            if self.state not in (IDLE,) and self.glide_target is None:
                self.state = IDLE
        elif getattr(self, "rps_watching", False):
            # 🪨📄✂️ RPS LOCK: the cat is sitting beside the panel watching the
            # match. Same shape as the duck-hunt lock above — without it the
            # idle AI would happily wander off, nap, groom or go perch on a
            # window in the middle of the game. It only moves when _start_rps
            # glides it into place and _end_rps sends it home.
            self.groom_until = 0.0
            self.sleep_at = now + self.gcfg["sleep_seconds"]
            self.next_perch_try = now + 999
            self.next_corner_at = now + 999
            self._corner_until = 0.0
            if self.state not in (IDLE,) and self.glide_target is None:
                self.state = IDLE
        elif getattr(self, "cards_watching", False):
            # 🃏 BLACKJACK LOCK: the cat is dealing. Same shape as the RPS lock
            # above — without it the idle AI would wander off, nap, groom or go
            # perch on a window in the middle of a hand. It only moves when
            # _start_cards glides it onto the table and _end_cards sends it home.
            self.groom_until = 0.0
            self.sleep_at = now + self.gcfg["sleep_seconds"]
            self.next_perch_try = now + 999
            self.next_corner_at = now + 999
            self._corner_until = 0.0
            if self.state not in (IDLE,) and self.glide_target is None:
                self.state = IDLE
        elif mgr.guide_active:
            # 🧭 GUIDED TOUR LOCK: nothing interrupts the tour — no stretch,
            # overheat, scroll-play, typing, chase, hide, sleep, groom,
            # perch or corner-standing. The cat only glides to the spot it's
            # pointing at (its _glide_to is driven by the guide step) and
            # otherwise stands idle until the task finishes.
            self.groom_until = 0.0
            self.sleep_at = now + self.gcfg["sleep_seconds"]
            self.next_perch_try = now + 999
            self.next_corner_at = now + 999
            self._corner_until = 0.0
            if self.state not in (IDLE,):
                self.state = IDLE
        elif now < mgr.stretch_until:
            self.state = STRETCH
            pass
        elif overheat and not want_peek:
            if self.state != OVERHEAT and now - self.last_overheat_say > 8:
                self.last_overheat_say = now
                self.say(random.choice(["so much typing!!", "*tak tak tak*",
                                        "slow down!!"]), 2)
            self.state = OVERHEAT
            if random.random() < 0.25:
                r = self.cat_rect()
                self.steam.append({
                    "x": r.left() + random.randint(20, r.width() - 20),
                    "y": r.top() + 6, "vy": 1.3, "life": 1.2,
                    "seed": random.random() * 6})
        elif (inputs.scrolling() and not want_peek
              and inputs.last_scroll >= inputs.last_key
              and not self.mgr.cfg["global"].get("guard_mode", False)):
            if self.state != SCROLLPLAY and now - self.last_scroll_say > 10:
                self.last_scroll_say = now
                self.say("paper!!", 1.2)
            self.state = SCROLLPLAY
        elif typing_now and not want_peek \
                and not self.mgr.cfg["global"].get("guard_mode", False):
            self.state = KNEAD
        elif inputs.scrolling() and not want_peek \
                and not self.mgr.cfg["global"].get("guard_mode", False):
            if self.state != SCROLLPLAY and now - self.last_scroll_say > 10:
                self.last_scroll_say = now
                self.say("paper!!", 1.2)
            self.state = SCROLLPLAY
        elif self.state == CHASE:
            self._chase_step(cur, now, dt)
        elif start_chase and (not want_peek or
                              (self.manual_peek
                               and not self.gcfg.get("hide_mode", False)
                               and not mgr.fullscreen_active)):
            if self.peeking:
                # hidden by a wiggle — a laser wiggle lures it back out!
                self.manual_peek = False
                self.peeking = False
                self._peek_was_fs = False
                self._saved_pos = None       # no going back; the chase is on
            if self.perch_hwnd is not None:
                self._end_perch(go_home=False)
            self.state = CHASE
            self._wig_times.clear()
            self.glide_target = None
            self._sync_float()
            self.say("!", 1)
        elif want_peek:
            if not self.peeking:
                self._log_event("hide: " + ", ".join(
                    w for w, on in (("wiggle/manual", self.manual_peek),
                                    ("fullscreen app", mgr.fullscreen_active),
                                    ("hide mode", self.gcfg.get("hide_mode", False)))
                    if on))
                self._peek()
            self.state = PEEK
            if (mgr.fullscreen_active and not self.manual_peek
                    and not self.gcfg.get("hide_mode", False)):
                self._peek_was_fs = True
        elif mgr.ai_busy:
            self.state = THINK
        elif mgr.agent_working:
            self.state = THINK
            if self.index == 0 and now > self.next_think_bubble:
                self.next_think_bubble = now + random.uniform(6, 12)
                self.say(random.choice(["…", "thinking along…", "hmmm",
                                        f"go {mgr.agent_label}!"]), 1.8)
        elif mgr.music_on and self.gcfg.get("dance_music", True):
            self.state = DANCE
            if now > self.next_note and len(self.notes) < 4:
                self.next_note = now + random.uniform(0.5, 1.1)
                r = self.cat_rect()
                self.notes.append({
                    "x": r.center().x() + random.randint(-14, 22),
                    "y": r.top() + 4, "vy": 0.9, "life": 2.2,
                    "seed": random.random() * 6})
        elif now > self.sleep_at \
                and not self.mgr.cfg["global"].get("guard_mode", False) \
                and (self.state == SLEEP or not mgr.apps_open()):
            if self.state != SLEEP:
                self.yawn_until = now + 0.9
                self._log_event("sleep: no activity for "
                                f"{self.gcfg['sleep_seconds']} s"
                                + (" (corner nap)" if getattr(self, "_corner_naps", False) else ""))
            self.state = SLEEP
            if now > self.next_zzz and len(self.zzz) < 3:
                self.next_zzz = now + 1.4
                r = self.cat_rect()
                self.zzz.append({"x": r.center().x() + 20, "y": r.top() + 10,
                                 "vy": 0.7, "life": 2.5,
                                 "seed": random.random() * 6})
        else:
            self.state = IDLE
            if now > self.next_blink:
                self.blink_until = now + 0.18
                self.next_blink = now + random.uniform(2.5, 7)
            guarding = self.gcfg.get("guard_mode", False)
            if guarding and self._guard_return_at \
                    and now >= self._guard_return_at \
                    and self.glide_target is None:
                # the hold-over-the-intruder pause is done: back to post
                self._guard_return_at = 0.0
                post = self._guard_post_point()
                if abs(self.x() - post.x()) > 30 \
                        or abs(self.y() - post.y()) > 30:
                    self.say("back to my post. 🫡", 1.6)
                    self._sync_float()
                    self._glide_to(post, speed=700)
            if (now > self.next_groom and now > self.groom_until
                    and not guarding):        # no grooming on duty — focus.
                self.groom_until = now + 2.6
                self.next_groom = now + random.uniform(30, 80)
            if (self.gcfg.get("window_perch", True)
                    and not guarding          # stay at the guard post
                    and not mgr.guide_active  # not while showing you around
                    and now > self.next_perch_try
                    and self.perch_hwnd is None
                    and self.perch_pending is None
                    and self.glide_target is None
                    and not self.peeking
                    and not mgr.fullscreen_active):
                lo, hi = mgr.perch_interval()
                self.next_perch_try = now + random.uniform(lo, hi)
                self.try_perch()

            # ---- feeding: an empty bowl pulls the cat over to beg 🥣 ----
            gg = mgr.cfg["global"]
            if (gg.get("feeding", False) and mgr._bowl is not None
                    and (gg.get("food_level", 1.0) <= 0
                         or gg.get("water_level", 1.0) <= 0)
                    and now > getattr(self, "_next_beg", 0)
                    and not guarding and not mgr.guide_active
                    and self.perch_hwnd is None and self.glide_target is None
                    and not self.peeking and not self.dragging
                    and not mgr.fullscreen_active):
                self._next_beg = now + random.uniform(150, 300)   # every few min
                b = mgr._bowl.frameGeometry()
                # sit just left of the bowls, bottoms aligned
                tx = b.left() - self.width() + int(0.2 * self.width())
                ty = b.bottom() - self.height() + TOP_MARGIN
                scr2 = QGuiApplication.primaryScreen().availableGeometry()
                tx = max(scr2.left(), min(tx, scr2.right() - self.width()))
                ty = max(scr2.top(), min(ty, scr2.bottom() - self.height()))
                self._glide_to(QPoint(tx, ty), speed=300)
                hungry = gg.get("food_level", 1.0) <= 0
                thirsty = gg.get("water_level", 1.0) <= 0
                if hungry and thirsty:
                    msg = ["bowls are empty… 🥺", "meow?? 🍽💧", "*stares at bowls*"]
                elif hungry:
                    msg = ["food please? 🥺🍖", "*taps the empty bowl*",
                           "meow… I'm hungry 🍽"]
                else:
                    msg = ["water please? 💧🥺", "*nudges the water bowl*",
                           "thirsty… 💧"]
                self.say(random.choice(msg), 4)

            # go stand in a corner now and then (opt-in, Behavior menu)
            if self._corner_going:
                # walking to the corner — when we arrive, start standing
                self.sleep_at = now + self.gcfg["sleep_seconds"]
                if self.glide_target is None:
                    self._corner_going = False
                    # stand a little while, THEN doze off in the corner
                    self._corner_until = now + random.uniform(15, 45)
                    self._corner_naps = True
            elif now < self._corner_until:
                # standing in the corner: stay put, don't re-trigger
                self.sleep_at = now + self.gcfg["sleep_seconds"]
            elif getattr(self, "_corner_naps", False) \
                    and self.state != SLEEP \
                    and self.perch_hwnd is None \
                    and not mgr.apps_open():
                # done standing → curl up and sleep right here in the corner
                # (stays asleep until you touch/pet it to wake it)
                self.state = SLEEP
                self.groom_until = 0.0
            elif (self.gcfg.get("corner_stand", False)
                    and not guarding
                    and not mgr.guide_active
                    and now > self.next_corner_at
                    and self.perch_hwnd is None
                    and self.perch_pending is None
                    and self.glide_target is None
                    and not self.peeking
                    and not mgr.fullscreen_active):
                lo, hi = mgr.corner_interval()
                self.next_corner_at = now + random.uniform(lo, hi)
                self._go_to_corner(now)

        if self.state != PEEK and self.peeking:
            was_fs = self._peek_was_fs
            self._peek_was_fs = False
            self._unpeek(cancel=True)
            if was_fs:                       # fullscreen ended — pop back up
                self.state = IDLE
                self.say(random.choice(
                    ["mrrp! is it over? 👀", "back! 😺", "phew, that's better."
                     ]), 1.8)
        if self.state != STRETCH and self.grow > 1.0:
            self._set_grow(False)

        self.wobble *= 0.92
        self.mochi += (1.0 - self.mochi) * 0.35   # spring back after drag
        self.update()

    # ------------------------------------------------------------- peeking --
    def _log_event(self, text):
        """Why the cat hid / fell asleep (events.log). Off in releases;
        set SONDERCAT_DEBUG=1 to turn it on."""
        if not os.environ.get("SONDERCAT_DEBUG"):
            return
        try:
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "events.log")
            lines = []
            if os.path.exists(path):
                with open(path, encoding="utf-8") as fh:
                    lines = fh.read().splitlines()[-39:]
            lines.append(time.strftime("%H:%M:%S ") + text)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
        except Exception:
            pass

    def _gravity(self):
        return bool(self.gcfg.get("gravity", True))

    def _floor_y(self, pt=None):
        """Window y that puts the feet on the floor (taskbar top)."""
        scr = None
        if pt is not None:
            scr = QGuiApplication.screenAt(pt + QPoint(self.width() // 2,
                                                       self.height() // 2))
        scr = scr or self.screen() or QGuiApplication.primaryScreen()
        # a padded window (parachute/jetpack/aura room) sits higher by the pad
        return (scr.availableGeometry().bottom() - self._feet_offset()
                - getattr(self, "_aura_pad", 0))

    def _on_floor(self, y=None, pt=None):
        return abs((self.y() if y is None else y) - self._floor_y(pt)) <= 6

    def _drop_on_window(self):
        """Let go of the cat above a window: it lands on that window's top
        edge and sits there (moves with the window, falls off if it closes).
        With gravity it falls onto the nearest window below its feet; without
        gravity it only snaps on when dropped right at the edge."""
        if (self.mgr.cfg["global"].get("guard_mode", False)
                or self.glide_target is not None):
            return False
        try:
            cx = self.x() + self.width() // 2
            feet = self.y() + self._feet_offset() + getattr(self, "_aura_pad", 0)
            reach = 10 ** 6 if self._gravity() else 70
            dpr = self._dpr()
            best = None
            log = [f"drop cx={cx} feet={feet} gravity={self._gravity()}"]
            for hwnd, (l, t, r, b), _xs in self._perch_targets():
                why = ""
                if not (l + 10 <= cx <= r - 10):
                    why = "not under the cat"
                # dropped above the top, or onto the window's title-bar area
                # (feet a little below the top edge): both land on the top
                elif not (feet - 160 <= t <= feet + reach):
                    why = "top too far"
                elif not self._showing_at(hwnd, cx * dpr, t * dpr + 8 * max(1, dpr)):
                    why = "top covered here"       # another window over it
                elif best is None or t < best[1][1]:
                    best = (hwnd, (l, t, r, b))
                log.append(f"  {hwnd} l={l} t={t} r={r} b={b} {why or 'ok'}")
            if os.environ.get("SONDERCAT_DEBUG"):
                try:
                    with open(os.path.join(os.path.dirname(os.path.abspath(
                            __file__)), "drop_debug.log"), "w",
                            encoding="utf-8") as fh:
                        fh.write("\n".join(log) + "\n")
                except Exception:
                    pass
            if best is None:
                return False
            hwnd, (l, t, r, b) = best
            x = max(l, min(self.x(), r - self.width()))
            y = t - self._feet_offset()
            if self.perch_hwnd is not None:
                self._end_perch(go_home=False)
            # when it gets bored up there it heads for the floor below
            self.perch_home = QPoint(x, self._floor_y(QPoint(x, y)))
            self.perch_pending = hwnd
            self.perch_offx = x - l
            self._glide_to(QPoint(x, y), speed=120)
            self._jet = False
            if y - self.y() > 6:                 # a real drop: fall onto it
                self._grav_fall = True
                self._falling = True
                self._parachute = False
            return True
        except Exception:
            return False

    def _settle_by_gravity(self):
        """Gravity: a cat left hanging in mid-air (dropped, or found there
        at start-up) falls to the floor. Window perches, the guard post and
        game spots are surfaces/jobs, so those stay put."""
        if (not self._gravity() or self.dragging or self.glide_target is not None
                or self.perch_hwnd is not None or self.perch_pending is not None
                or self.peeking or self.duck_gunner
                or getattr(self, "rps_watching", False)
                or getattr(self, "cards_watching", False)
                or self.mgr.cfg["global"].get("guard_mode", False)
                or self._on_floor()):
            return
        g = self._ground_point()
        self._glide_to(g, speed=120)
        self._jet = False
        self._grav_fall = True
        self._falling = True
        self._parachute = False

    def _glide_to(self, pt, speed=1100):
        self.glide_target = QPoint(pt)
        self.glide_speed = speed
        self._grav_fall = False
        # gravity: walking only happens floor-to-floor. Going UP is flown
        # with the jetpack; going DOWN is a drop (a little hop down falls,
        # a long way down opens the parachute).
        self._jet = False
        if self._gravity() and not (self._on_floor()
                                    and self._on_floor(pt.y(), pt)):
            drop = pt.y() - self.y()
            if drop > 6:
                self._falling = True
                if drop > 150:
                    self._parachute = True
                    self.glide_speed = 160
                else:
                    self._parachute = False
                    self._grav_fall = True
                    self.glide_speed = 120
            else:
                self._jet = True
                self.glide_speed = min(speed, 650)
        self._sync_float()

    def _glide_step(self, dt):
        tx, ty = self.glide_target.x(), self.glide_target.y()
        dx, dy = tx - self._fx, ty - self._fy
        d = math.hypot(dx, dy)
        if d < 8:
            self.move(self.glide_target)
            self._sync_float()
            self.glide_target = None
            self._jet = False
            self._grav_fall = False
            return
        if getattr(self, "_grav_fall", False):    # falling: speed up
            self.glide_speed = min(2400.0, self.glide_speed + 2600.0 * dt)
        step = min(d, getattr(self, 'glide_speed', 1100) * dt)
        self._move_dist = getattr(self, "_move_dist", 0.0) + step
        self._fx += step * dx / d
        self._fy += step * dy / d
        if dx > 24:
            self.flip = False
        elif dx < -24:
            self.flip = True
        self.move(int(round(self._fx)), int(round(self._fy)))

    def _peek(self):
        if self.peeking:
            return
        self.peeking = True
        self._saved_pos = self.pos()
        tx = self._peek_x
        self._peek_x = None
        if tx is not None:
            scr = QGuiApplication.screenAt(QPoint(tx, 0)) \
                or self.screen() or QGuiApplication.primaryScreen()
            g = scr.availableGeometry()      # excludes the taskbar
            x = max(g.left(), min(tx - self.width() // 2,
                                  g.right() - self.width()))
        else:
            scr = self.screen() or QGuiApplication.primaryScreen()
            g = scr.availableGeometry()
            x = max(g.left(), min(self.x(), g.right() - self.width()))
        # trot over to hide (it used to dash there at full speed)
        self._glide_to(QPoint(x, g.bottom() - self.height() + 1), speed=420)

    def _stand_up_here(self):
        """Exit hiding by standing up at the bottom — no gliding home."""
        self.manual_peek = False
        self.peeking = False
        self._saved_pos = None
        try:
            g = self._ground_point()
            self.move(g)
            self._sync_float()
        except Exception:
            pass
        self.state = IDLE
        self.update()

    def _unpeek(self, cancel=True):
        if cancel:
            self.manual_peek = False
        if not self.peeking:
            return
        self.peeking = False
        if self._saved_pos is not None:
            self._glide_to(self._saved_pos, speed=420)
            self._saved_pos = None

    # ------------------------------------------------------------- chasing --
    def _dist_to_cursor(self, cur):
        c = self.mapToGlobal(self.cat_rect().center())
        return math.hypot(cur.x() - c.x(), cur.y() - c.y())

    _CJ_DUR = 0.42                       # one small hop, take-off to landing
    _CJ_CROUCH = 0.14                    # wind-up before it springs

    def _chase_jump(self, cur, now, dt):
        """Gravity chase: under the pointer, the cat LEAPS at it. Returns
        'caught', 'air' (mid-leap, keep going) or None (on the floor)."""
        t0 = getattr(self, "_cj_t0", None)
        if t0 is None:
            return None
        f = (now - t0 - self._CJ_CROUCH) / self._CJ_DUR
        floor = self._floor_y()
        if f < 0:
            return "air"                          # crouching
        if f >= 1.0:                               # landed
            self._cj_t0 = None
            self.move(self.x(), floor)
            self._sync_float()
            if getattr(self, "_cj_caught", False):
                return "caught"
            self._cj_tries = getattr(self, "_cj_tries", 0) + 1
            return None
        # drift sideways with the pointer while airborne
        c = self.mapToGlobal(self.cat_rect().center())
        self._fx += max(-260 * dt, min(260 * dt, cur.x() - c.x()))
        h = self._cj_h * math.sin(math.pi * f)
        self._fy = floor - h
        self.move(int(round(self._fx)), int(round(self._fy)))
        if 0.25 < f < 0.75 and not getattr(self, "_cj_caught", False):
            head = self.mapToGlobal(self.cat_rect().center())
            head.setY(self.mapToGlobal(self.cat_rect().topLeft()).y()
                      + self.cat_rect().height() // 4)
            if math.hypot(cur.x() - head.x(), cur.y() - head.y()) < 75:
                self._cj_caught = True             # got it in mid-air!
        return "air"

    def _chase_step(self, cur, now, dt):
        c = self.mapToGlobal(self.cat_rect().center())
        dx, dy = cur.x() - c.x(), cur.y() - c.y()
        if self._gravity():
            # gravity: run along the floor under the pointer, and leap up at
            # it when it's overhead (drops down first if it starts up high)
            j = self._chase_jump(cur, now, dt)
            if j == "air":
                return
            dy = self._floor_y() - self.y()
            self._jet = False
            self._chase_drop = dy > 6             # hops down first
            if j != "caught" and not self._chase_drop and abs(dx) < 80:
                above = c.y() - cur.y()
                if above > 70:                     # overhead: jump for it
                    if getattr(self, "_cj_tries", 0) >= 3:
                        self.state = IDLE          # too high, give up
                        self.chase_cooldown = now + 6
                        self._cj_tries = 0
                        self.say(random.choice(["hmph. too high 😾",
                                                "I'll get you later.",
                                                "not worth it."]), 2.0)
                        return
                    self._cj_t0 = now
                    self._cj_caught = False
                    self._cj_h = float(min(above + 10,
                                           0.8 * self.cat_rect().height()))
                    self._sync_float()
                    return
            if j == "caught":
                dx, dy = 0, 0                      # landed with it: caught
            elif abs(dx) >= 80:
                dy = dy if self._chase_drop else 0
        d = math.hypot(dx, dy)
        if d < 70:
            self._cj_tries = 0
            self._jet = False
            self._chase_drop = False
            self.state = IDLE
            self.chase_cooldown = now + 4
            if self.gcfg.get("guard_mode", False):
                # intruder neutralised — stand over it a moment, THEN march
                # back to the watchtower (don't teleport back instantly)
                self.say(random.choice([
                    "intruder caught! 😼", "got you. hold still…",
                    "perimeter breach — detained. 🫡"]), 2.0)
                hold = random.uniform(3.0, 5.0)
                self._guard_return_at = now + hold
                self.chase_cooldown = now + hold + 0.5   # no re-pounce yet
            else:
                self.say(random.choice(["gotcha!", "hmph.", ":3"]), 1.5)
            return
        speed = 340.0                       # px / second, smooth
        step = min(speed * dt, d)
        self._move_dist = getattr(self, "_move_dist", 0.0) + step
        self._fx += step * dx / d
        self._fy += step * dy / d
        # direction (with hysteresis) — used to lean into the run
        if dx > 24:
            self.flip = False
        elif dx < -24:
            self.flip = True
        scr = self.screen() or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        self._fx = max(g.left() - 20.0,
                       min(self._fx, float(g.right() - self.width() + 20)))
        self._fy = max(float(g.top()),
                       min(self._fy, float(g.bottom() - self.height() + 10)))
        nx, ny = int(round(self._fx)), int(round(self._fy))
        if (nx, ny) != (self.x(), self.y()):
            self.move(nx, ny)

    # -------------------------------------------------------- mouse events --
    def wheelEvent(self, ev):
        amt = abs(ev.angleDelta().y()) / 120.0 or 1.0
        self.mgr.inputs._native_scroll(amt)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            # a touch wakes a corner nap (it sleeps until you touch it)
            if getattr(self, "_corner_naps", False):
                self._corner_naps = False
                self._corner_until = 0.0
                self.next_corner_at = time.time() + random.uniform(120, 300)
            if self.state == SLEEP and not self.peeking:
                # poked while asleep: jolts awake instead of being picked up
                t = time.time()
                self.state = IDLE
                self.sleep_at = t + self.gcfg["sleep_seconds"]
                self.startle_until = t + 0.9
                self._startle_t0 = t
                self.startle_cooldown = t + 2
                if not self._new_art():            # classic keeps its jolt
                    self.jump_until = t + 0.45
                    self.wobble = 10
                self.say(random.choice(["!!!", "WHA-?! 🙀", "hsss!! 🙀",
                                        "HUH?!", "I'm up! I'm up!"]), 1.4)
                self.update()
                return
            if self.peeking:
                if self.gcfg.get("hide_mode", False):
                    return              # firm hide: only the menu wakes it
                self._stand_up_here()
                return
            if self.mgr.cfg["global"].get("guard_mode", False):
                self.jump_until = max(self.jump_until, time.time() + 0.5)
                self.wobble = min(self.wobble + 5, 16)
                self.say(random.choice([
                    "HEY! hands off! 😾", "do NOT grab the guard!",
                    "hsss!! 😾", "I'm ARMED, you know.",
                    "unauthorized touch!!"]), 1.6)
            self.dragging = True
            self.glide_target = None
            self._parachute = False       # grabbed mid-air: chute packed away
            self._falling = False
            self.drag_offset = ev.globalPosition().toPoint() - self.pos()
            # the cat should hang from its raised paws (top-center of sprite)
            self._drag_target_offset = QPoint(
                self.width() // 2,
                TOP_MARGIN + int(1.5 * self.scale))
            self._drag_prev_cursor = ev.globalPosition().toPoint()
            self._sw_t = None                     # swing starts still
            self._drag_room = int(0.42 * sprites.GRID_H * self.scale)
            if self._new_art():
                # the new cat hangs from its raised paws at the box top;
                # its legs need room below the box
                k = self._art_k() * self.grow
                self._drag_target_offset = QPoint(
                    self.width() // 2, TOP_MARGIN + int(10 * k))
                self._drag_room = int(150 * k)
            self.setFixedSize(self.width(), self.height() + self._drag_room)
            self._last_drag_x = ev.globalPosition().toPoint().x()
            self._last_drag_dir = 0
        elif ev.button() == Qt.RightButton:
            self.build_short_menu().exec(ev.globalPosition().toPoint())

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.dragging:
            self.dragging = False
            self._drag_room = 0
            self._resize_to_sprite()
            if self.state == DRAG:
                self.state = IDLE
            self._sync_float()
            if self.gcfg.get("guard_mode", False):
                post = self._guard_post_point()
                if (abs(self.x() - post.x()) > 40
                        or abs(self.y() - post.y()) > 40):
                    self.say(random.choice(
                        ["back to my post. 😾", "I have a JOB to do.",
                         "nice try. resuming patrol."]), 2.2)
                    self._glide_to(post, speed=600)
            if not self._drop_on_window():
                self._settle_by_gravity()             # let go mid-air: falls
            self.mgr.save_all()

    def _swing_step(self, cur_x):
        """Held by the scruff: the body is a pendulum hanging from the
        pointer. Moving the pointer sideways makes the legs lag behind and
        swing back; the scruff itself never leaves the pointer."""
        t = time.monotonic()
        t0 = getattr(self, "_sw_t", None)
        if t0 is None or t - t0 > 0.5:            # fresh grab: hang still
            self._sw_t, self._sw_x, self._sw_vx = t, cur_x, 0.0
            self._sw_th, self._sw_om = 0.0, 0.0
            return
        dt = t - t0
        if dt < 0.004:
            return
        self._sw_t = t
        vx = (cur_x - self._sw_x) / dt
        self._sw_x = cur_x
        a_s = 1.0 - math.exp(-dt / 0.035)         # smooth the pointer speed
        vx_s = self._sw_vx + (vx - self._sw_vx) * a_s
        acc = max(-25000.0, min(25000.0, (vx_s - self._sw_vx) / dt))
        self._sw_vx = vx_s
        L = max(30.0, 180.0 * self._art_k() * self.grow)   # pivot -> body
        th, om = self._sw_th, self._sw_om
        n = max(1, int(dt / 0.008) + 1)
        h = dt / n
        for _ in range(n):                        # pendulum on a moving pivot
            al = -(49.0 * math.sin(th)) + (acc / L) * math.cos(th) - 3.4 * om
            om += al * h
            th += om * h
        lim = 0.5
        if abs(th) > lim:                         # don't fling it round
            th = math.copysign(lim, th)
            om *= -0.3
        self._sw_th, self._sw_om = th, om

    def mouseMoveEvent(self, ev):
        gp = ev.globalPosition().toPoint()
        if self.dragging:
            self.move(gp - self.drag_offset)
            self._sync_float()
            dx = gp.x() - self._last_drag_x
            if abs(dx) > 3:
                direction = 1 if dx > 0 else -1
                if direction != self._last_drag_dir and self._last_drag_dir:
                    self.wobble = min(self.wobble + 4.5, 16)
                self._last_drag_dir = direction
            self._last_drag_x = gp.x()
            return
        if self.state in (IDLE, KNEAD, SLEEP, THINK, PEEK):
            x0, y0, x1, y1 = (sprites.PEEK_HEAD_RECT if self.state == PEEK
                               else sprites.HEAD_RECT)
            head = QRect(self.side + x0 * self.scale,
                         TOP_MARGIN + y0 * self.scale,
                         (x1 - x0) * self.scale, (y1 - y0) * self.scale)
            if self._new_art():
                head = self._art_head_rect()
            if head.contains(ev.position().toPoint()):
                self.pet_accum += 1
                now = time.time()
                guarding = self.mgr.cfg["global"].get("guard_mode", False)
                # track a continuous petting session: if it's been a moment
                # since the last head-wiggle, this is a fresh session
                if now - getattr(self, "_pet_last_move", 0) > 0.6:
                    self._pet_started = now
                self._pet_last_move = now
                if self.pet_accum > 14 and now - self.last_pet_heart > 0.45:
                    self.last_pet_heart = now
                    self.pet_accum = 0
                    if guarding:
                        # no petting on duty — it gets MAD
                        self.jump_until = max(self.jump_until, now + 0.5)
                        if random.random() < 0.6:
                            self.say(random.choice([
                                "don't touch me! 😾", "HANDS OFF.",
                                "I'm on duty!", "grrr… 😾", "hsss!"]), 1.4)
                    else:
                        # only start reacting after ~1s of continuous petting
                        # — hearts, purr and "purrr…" all wait for the same cue
                        petted_for = now - getattr(self, "_pet_started", now)
                        if petted_for > 1.0:
                            r = self.cat_rect()
                            heart_y = (head.top() + 4 if self.state == PEEK
                                       else r.top() + 8)
                            self.hearts.append({
                                "x": r.left() + random.randint(20, r.width() - 20),
                                "y": heart_y, "vy": 1.1, "life": 1.6,
                                "seed": random.random() * 6})
                            self._petting_until = now + 5.0
                            if _sounds_enabled(self.gcfg) \
                                    and not self._purring:
                                self._purring = True
                                try:
                                    if self.mgr._sfx is None:
                                        self.mgr._sfx = SoundFX(
                                            self.mgr.cfg["global"].get("sound_volume", 1.0))
                                    self.mgr._sfx.purr(loop=True)
                                except Exception:
                                    pass
                            if random.random() < 0.3:
                                self.say(random.choice(
                                    ["purrr…", "prrrp", "♥"]), 1.2)
                    if self.state == SLEEP \
                            and not self.gcfg.get("force_sleep") \
                            and not self.perch_asleep:
                        self.sleep_at = now + self.gcfg["sleep_seconds"]
                        self.state = IDLE

    # ------------------------------------------------- window perching ------
    _WIN32 = None

    @classmethod
    def _win32(cls):
        if cls._WIN32 is not None:
            return cls._WIN32
        import ctypes
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsWindow.restype = wintypes.BOOL
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL
        u.IsIconic.argtypes = [wintypes.HWND]
        u.IsIconic.restype = wintypes.BOOL
        u.IsZoomed.argtypes = [wintypes.HWND]
        u.IsZoomed.restype = wintypes.BOOL
        try:
            u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            u.getlong = u.GetWindowLongPtrW
        except AttributeError:
            u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            u.GetWindowLongW.restype = ctypes.c_long
            u.getlong = u.GetWindowLongW
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR,
                                    ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.GetWindowRect.argtypes = [wintypes.HWND,
                                    ctypes.POINTER(wintypes.RECT)]
        u.GetWindowRect.restype = wintypes.BOOL
        u.WindowFromPoint.argtypes = [wintypes.POINT]
        u.WindowFromPoint.restype = wintypes.HWND
        u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetAncestor.restype = wintypes.HWND
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                         wintypes.LPARAM)
        u.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
        try:
            d = ctypes.WinDLL("dwmapi")
            d.DwmGetWindowAttribute.argtypes = [wintypes.HWND,
                                                wintypes.DWORD,
                                                ctypes.c_void_p,
                                                wintypes.DWORD]
            d.DwmGetWindowAttribute.restype = ctypes.c_long
        except Exception:
            d = None
        cls._WIN32 = (ctypes, wintypes, u, d, WNDENUMPROC)
        return cls._WIN32

    def _win_cloaked(self, hwnd):
        ctypes, wintypes, u, d, _ = self._win32()
        if d is None:
            return False
        val = wintypes.DWORD(0)
        if d.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(val),
                                   ctypes.sizeof(val)) == 0:
            return val.value != 0
        return False

    def _win_rect_raw(self, hwnd):
        ctypes, wintypes, u, d, _ = self._win32()
        r = wintypes.RECT()
        ok = False
        if d is not None:
            ok = d.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r),
                                         ctypes.sizeof(r)) == 0
        if not ok and not u.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        return (r.left, r.top, r.right, r.bottom)

    def _win_rect(self, hwnd):
        raw = self._win_rect_raw(hwnd)
        if raw is None:
            return None
        dpr = self._dpr()
        return tuple(int(v / dpr) for v in raw)

    def _showing_at(self, hwnd, px, py):
        """Is `hwnd` the window actually visible at physical point (px,py)?
        Returns True/False, or None when our own cat covers the point."""
        try:
            ctypes, wintypes, u, d, _ = self._win32()
            pt = wintypes.POINT(int(px), int(py))
            top = u.WindowFromPoint(pt)
            if not top:
                return False
            root = u.GetAncestor(top, 2) or top
            if int(root) in {int(c.winId()) for c in self.mgr.cats}:
                return None
            return int(root) == int(hwnd)
        except Exception:
            return True          # never evict on probe errors

    def _visible_top_xs(self, hwnd, raw):
        """Logical x positions along the window top that are truly showing."""
        l, t, r, b = raw
        dpr = self._dpr()
        out = []
        for frac in (0.2, 0.5, 0.8):
            px = l + (r - l) * frac
            if self._showing_at(hwnd, px, t + 8 * max(1, dpr)):
                out.append(int(px / dpr))
        return out
    def _feet_offset(self):
        if self._new_art():
            return TOP_MARGIN + int(ART_GROUND * self._art_k())
        return TOP_MARGIN + int((sprites.GRID_H - 2) * self.scale)

    def _dpr(self):
        try:
            return float(self.screen().devicePixelRatio()) or 1.0
        except Exception:
            return 1.0

    def _perch_headroom(self):
        """How much screen the cat needs above a window top to sit on it:
        its own height (ears included), not the empty margin above it."""
        if self._new_art() and CAT_ART.has("sit_a"):
            f = CAT_ART.frames["sit_a"]
            return int((f["gy"] - f.get("top", 0)) * self._art_k() * self.grow) + 6
        return self._feet_offset()

    def _perch_targets(self):
        """Visible, non-minimized, decent-sized top-level windows."""
        if platform.system() != "Windows":
            return []
        try:
            ctypes, wintypes, u, d, WNDENUMPROC = self._win32()
            own = {int(c.winId()) for c in self.mgr.cats}
            out = []

            def cb(hwnd, _l):
                try:
                    if int(hwnd) in own or not u.IsWindowVisible(hwnd) \
                            or u.IsIconic(hwnd):
                        return True
                    if u.GetWindowTextLengthW(hwnd) == 0:
                        return True
                    cls = ctypes.create_unicode_buffer(64)
                    u.GetClassNameW(hwnd, cls, 64)
                    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd",
                                     "SondeRcatSetup"):
                        return True
                    if self._win_cloaked(hwnd):
                        return True          # ghost: not really on screen
                    if u.getlong(hwnd, -20) & 0x00000080:
                        return True          # WS_EX_TOOLWINDOW
                    raw = self._win_rect_raw(hwnd)
                    if raw is None:
                        return True
                    dpr = self._dpr()
                    rect = tuple(int(v / dpr) for v in raw)
                    l_, t_, r_, b_ = rect
                    if r_ - l_ < 380 or b_ - t_ < 260:
                        return True
                    if t_ - self._perch_headroom() < 4:
                        return True          # no headroom for the cat
                    xs = self._visible_top_xs(hwnd, raw)
                    if not xs:
                        return True          # buried under other windows
                    out.append((int(hwnd), rect, xs))
                except Exception:
                    pass
                return True

            u.EnumWindows(WNDENUMPROC(cb), 0)
            return out
        except Exception:
            return []

    def _perch_query(self, hwnd):
        """('ok', rect) while perchable; 'minimized'; 'gone'."""
        if platform.system() != "Windows":
            return "gone"
        try:
            _c, _w, u, _d, _p = self._win32()
            if not u.IsWindow(hwnd) or not u.IsWindowVisible(hwnd):
                return "gone"
            if u.IsIconic(hwnd):
                return "minimized"
            if u.IsZoomed(hwnd):
                return "maximized"
            if self._win_cloaked(hwnd):
                return "minimized"
            rect = self._win_rect(hwnd)
            if rect is None:
                return "gone"
            return ("ok", rect)
        except Exception:
            return "gone"

    def _ground_point(self):
        scr = self.screen().availableGeometry()
        gx = max(scr.left() + 8,
                 min(self.x(), scr.right() - self.width() - 8))
        gy = scr.bottom() - self._feet_offset()
        return QPoint(gx, gy)

    def _enter_duck_corner(self):
        """Easter-egg: plant the cat in the bottom-LEFT corner as the gunner."""
        if self.perch_hwnd is not None:
            self._end_perch(go_home=False)
        self.state = IDLE
        self.manual_peek = False
        self.groom_until = 0.0
        self._corner_going = False
        self._corner_until = 0.0
        self._corner_naps = False
        self._sync_float()
        scr = self.screen().availableGeometry()
        gy = scr.bottom() - self._feet_offset()
        gx = scr.left() + 8
        self._glide_to(QPoint(gx, gy), speed=600)

    def _corner_point(self):
        """The bottom corner the cat is currently CLOSEST to (left or right),
        so it doesn't cross the whole screen or keep switching sides."""
        scr = self.screen().availableGeometry()
        gy = scr.bottom() - self._feet_offset()
        left_x = scr.left() + 6
        right_x = scr.right() - self.width() - 6
        cat_cx = self.x() + self.width() // 2
        screen_mid = (scr.left() + scr.right()) // 2
        gx = left_x if cat_cx <= screen_mid else right_x
        return QPoint(gx, gy)

    def _go_to_corner(self, now):
        """Amble over to the nearest screen corner and hang out there a while.
        The 'stand here' timer starts only once it ARRIVES (set in tick), so
        the walk doesn't eat into the standing time and it can't re-pick a
        corner mid-trip."""
        if self.perch_hwnd is not None:
            self._end_perch(go_home=False)
        self.state = IDLE
        self.groom_until = 0.0
        self._sync_float()
        self._glide_to(self._corner_point(), speed=260)
        self._corner_going = True          # en route to the corner
        self._corner_until = 0.0
        if random.random() < 0.6:
            self.say(random.choice(["off to my corner 🧍", "corner time.",
                                    "just gonna stand here.", "🧍"]), 2.0)

    def _guard_post_point(self):
        """Top-center of the current screen — the watchtower spot.
        Extra cats fan out left/right so they don't stack."""
        scr = self.screen().availableGeometry()
        i = self.index
        shift = ((i + 1) // 2) * (self.width() + 24) * (1 if i % 2 else -1)
        x = scr.center().x() - self.width() // 2 + shift
        x = max(scr.left() + 8, min(x, scr.right() - self.width() - 8))
        return QPoint(x, scr.top())

    def go_to_guard_post(self):
        """Guard mode ON: abandon whatever we're doing and take position
        at the top-center of the screen for the best view."""
        try:
            if self.perch_hwnd is not None or self.perch_pending is not None:
                self._end_perch(go_home=False)
            if self.peeking:
                self._unpeek(cancel=True)
        except Exception:
            pass
        self.manual_peek = False
        self.groom_until = 0.0
        self._corner_until = 0.0          # abandon any corner-standing
        self._corner_going = False
        self._corner_naps = False
        self._glide_to(self._guard_post_point(), speed=600)

    def _perch_covered(self, l, t, r, b):
        """Probe beside the cat: is our window's top edge still showing?"""
        if platform.system() != "Windows" or self.perch_hwnd is None:
            return False
        dpr = self._dpr()
        # a point next to the cat (never under it), just inside the top edge
        px = self.x() - 50
        if px < l + 10:
            px = self.x() + self.width() + 50
        px = max(l + 10, min(px, r - 10))
        res = self._showing_at(self.perch_hwnd, px * dpr,
                               (t + 8) * dpr)
        return res is False          # None (our own cat) never counts

    def try_perch(self, announce=False):
        targets = self._perch_targets()
        if not targets:
            if announce:
                self.say("no window… nap time then 💤", 2.5)
            # only walk to the floor if we're actually perched and need to
            # come down; if already on the ground, stay put and just wait
            # (crucial for "Instant" — otherwise it paces down endlessly)
            if self.perch_hwnd is not None:
                try:
                    self._end_perch(go_home=True)
                except Exception:
                    pass
            lo, hi = self.mgr.perch_interval()
            self.next_perch_try = time.time() + random.uniform(lo, hi * 1.3)
            return False
        choice = random.choice(targets)
        hwnd, (l, t, r, b) = choice[0], choice[1]
        xs = choice[2] if len(choice) > 2 else None
        if xs:
            x = random.choice(xs) + random.randint(-30, 30)
            x = max(l + 20, min(x, r - self.width() - 20))
        else:
            x = random.randint(l + 20, max(l + 20, r - self.width() - 20))
        y = t - self._feet_offset()
        self.perch_home = self.pos()
        self.perch_pending = hwnd
        self.perch_offx = x - l
        self._glide_to(QPoint(x, y), speed=300)   # walk, don't run
        return True


    def _draw_parachute(self, p, now):
        """Big pixel-art parachute above the cat while it drifts down.
        Canopy spans the full cat width (26 cells x 8 rows). Cell width
        always matches the sprite scale; cell HEIGHT flattens slightly at
        very large cat sizes where the fixed top margin runs out of room."""
        from PySide6.QtGui import QColor, QPen
        s = max(2, int(self.scale))
        top_row = getattr(CatWindow, "_DANGLE_TOP", None)
        if top_row is None:
            g = sprites.FRAMES.get("dangle", [])
            top_row = next((y for y, row in enumerate(g)
                            if any(c != "." for c in row)), 2)
            CatWindow._DANGLE_TOP = top_row
        head_top = TOP_MARGIN + top_row * s
        cx = self.cat_rect().center().x()
        rows_n = 8
        half_cells = 13                    # 26 cells: as wide as the cat
        strings_h = min(max(2 * s, 8), max(6, head_top // 4))
        cell_w = s
        cell_h = min(s, max(2, (head_top - strings_h - 2) // rows_n))
        max_half = (self.width() // 2 - 2) // cell_w
        half_cells = max(6, min(half_cells, max_half))
        canopy_h = rows_n * cell_h
        y0 = head_top - strings_h - canopy_h
        red = QColor("#d9534f"); cream = QColor("#f6ead8")
        dark = QColor("#4a2f1a")
        for ry in range(rows_n):
            frac = (ry + 1) / rows_n
            hw = max(3, int(round(half_cells * math.sqrt(frac * (2 - frac)))))
            yy = y0 + ry * cell_h
            for k in range(-hw, hw):
                col = red if ((k + 130) // 4) % 2 == 0 else cream
                if ry == 0 or k in (-hw, hw - 1):
                    col = dark             # outline: crown row + side edges
                p.fillRect(cx + k * cell_w, yy, cell_w, cell_h, col)
            if ry == rows_n - 1:           # scalloped dark rim on the bottom
                for k in range(-hw, hw, 4):
                    p.fillRect(cx + k * cell_w, yy + cell_h,
                               cell_w, max(2, cell_h // 2), dark)
        # strings: 4 of them, from the canopy edge down to the raised paws
        pen = QPen(dark); pen.setWidth(max(2, s // 2)); p.setPen(pen)
        yb = y0 + canopy_h
        paw_y = head_top + int(1.5 * s)
        p.drawLine(cx - (half_cells - 1) * cell_w, yb,
                   cx - int(2.5 * s), paw_y)
        p.drawLine(cx - (half_cells // 2) * cell_w, yb,
                   cx - int(1.2 * s), head_top + s)
        p.drawLine(cx + (half_cells // 2) * cell_w, yb,
                   cx + int(1.2 * s), head_top + s)
        p.drawLine(cx + (half_cells - 1) * cell_w, yb,
                   cx + int(2.5 * s), paw_y)

    def _parachute_to_ground(self, quiet=False):
        """Deploy the parachute and drift down to the floor from wherever the
        cat is (guard-post stand-down, lost perch, corner, …). If it's above
        the floor at all, it ALWAYS floats down under the canopy rather than
        walking."""
        try:
            g = self._ground_point()
            if g.y() - self.y() > self.scale:          # any real height → float
                self._glide_to(g, speed=160)
                self._falling = True
                self._parachute = True
                self._grav_fall = False
                self.glide_speed = 160
                if not quiet:
                    self.say("\u2602\ufe0f!", 1.4)
            else:
                self._glide_to(g, speed=400)           # already on the floor
        except Exception:
            pass

    def _fall_off(self, now):
        self._end_perch(go_home=False)
        try:
            # ☂ deploy the parachute: a slow, swaying drift to the ground
            # (instead of plummeting) — the cat hangs in its pickup pose
            # under a little canopy the whole way down.
            self._glide_to(self._ground_point(), speed=160)
            self._falling = True
            self._parachute = True
            self.say("☂️!", 1.4)
        except Exception:
            pass
        lo, hi = self.mgr.perch_interval()
        self.next_perch_try = now + random.uniform(lo, hi * 1.3)

    def _end_perch(self, go_home):
        self.perch_asleep = False
        self.perch_hwnd = None
        self.perch_pending = None
        if go_home and self.perch_home is not None:
            self._glide_to(self.perch_home, speed=300)
        self.perch_home = None

    def _perch_tick(self, now):
        if self._falling and self.glide_target is None:
            self._falling = False
            if getattr(self, "_parachute", False):
                self._parachute = False        # ☂ packed away
                self.say(random.choice(["☂️ smooth landing.", "phew. ☂️",
                                        "touchdown 🪂", "nailed it. 😌"]), 2.2)
            else:
                self.wobble = max(self.wobble, 3.0)
                self.say(random.choice(["oouch!!", "oof.", "😾 rude.",
                                        "I meant to do that."]), 2.2)
        if self.perch_pending is not None and self.glide_target is None:
            self.perch_hwnd = self.perch_pending
            self.perch_pending = None
            self.perch_until = now + random.uniform(90, 240)
            self._shake_strikes = 0
            self._cover_miss = 0
            nap_chance = self.mgr.cfg["global"].get(
                "perch_nap_chance", 0.0)
            if random.random() < nap_chance:
                # nap: commits to sleeping until physically disturbed
                self.perch_asleep = True
                self._log_event("sleep: napping on a window top")
                self.yawn_until = now + 0.9
                if random.random() < 0.7:
                    self.say(random.choice(["perfect nap spot 💤",
                                            "zzz spot acquired",
                                            "mine now. 💤"]), 2.5)
            else:
                # watch half: stays alert up there, keeping an eye on you
                self.sleep_at = now + self.gcfg["sleep_seconds"]
                if random.random() < 0.7:
                    self.say(random.choice(["nice view up here",
                                            "mine now.", "👀",
                                            "supervising."]), 2.5)
        if self.perch_hwnd is None:
            return
        q = self._perch_query(self.perch_hwnd)
        if q == "gone":
            self._perch_miss += 1
            if self._perch_miss < 3:
                return                      # transient hiccup: hold on
        else:
            self._perch_miss = 0
        if q == "gone" or q == "maximized":
            self._fall_off(now)              # dropped! (closed / maximized)
            return
        if q == "minimized":
            self._end_perch(go_home=False)
            # walk down to the bottom of the screen and settle for a nap
            try:
                g = self._ground_point()
                if abs(g.y() - self.y()) > 4:
                    self._glide_to(g, speed=300)
            except Exception:
                pass
            self.sleep_at = now               # doze off once settled
            lo, hi = self.mgr.perch_interval()
            self.next_perch_try = now + random.uniform(lo, hi)
            return
        _, (l, t, r, b) = q
        if self._perch_covered(l, t, r, b):
            self._cover_miss += 1
            if self._cover_miss > 22:        # ~0.7s: not just a menu popup
                self._end_perch(go_home=False)
                try:
                    g = self._ground_point()
                    if abs(g.y() - self.y()) > 4:
                        self._glide_to(g, speed=300)
                except Exception:
                    pass
                self.sleep_at = now
                lo, hi = self.mgr.perch_interval()
                self.next_perch_try = now + random.uniform(lo, hi)
                return
        else:
            self._cover_miss = 0
        if self.glide_target is not None and not self.dragging:
            return                     # walking/flying off: don't pin it here
        x = max(l + 6, min(l + self.perch_offx, r - self.width() - 6))
        y = t - self._feet_offset()
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)
            self._sync_float()
        # shaking the window under the cat: it objects
        self._perch_hist.append((now, l))
        pts = [(t_, l_) for (t_, l_) in self._perch_hist if now - t_ < 0.8]
        flips = 0
        last_dir = 0
        for i in range(1, len(pts)):
            d = pts[i][1] - pts[i - 1][1]
            if abs(d) < 12:
                continue
            direc = 1 if d > 0 else -1
            if last_dir and direc != last_dir:
                flips += 1
            last_dir = direc
        if flips >= 3 and now > self._shake_quiet_until:
            self._shake_quiet_until = now + 5
            self._perch_hist.clear()
            self._shake_strikes += 1
            if self._shake_strikes >= 2:     # shaken again: loses its grip
                self._fall_off(now)
                return
            self.perch_asleep = False        # rude awakening
            self.perch_until = max(self.perch_until,
                                   now + random.uniform(20, 60))
            self.wobble = max(self.wobble, 3.0)
            self.say(random.choice(["stop shaking!!", "hey!! stop moving",
                                    "woOoOah", "earthquake!! 🙀"]), 2.2)
        if now > self.perch_until and not self.perch_asleep:
            self._end_perch(go_home=True)
            lo, hi = self.mgr.perch_interval()
            self.next_perch_try = now + random.uniform(lo, hi)

    # -------------------------------------------------------------- render --
    def _frame_name(self):
        now = time.time()
        slow = int(now / 0.36) % 2          # time-based: smooth at any fps
        fast = int(now / 0.18) % 2
        if getattr(self, "_falling", False) and self.glide_target is not None:
            return "dangle"
        if self.glide_target is not None and self.state != DRAG:
            if getattr(self, "glide_speed", 1100) <= 600:
                return "run_a" if int(now / 0.34) % 2 else "run_b"
            return "run_a" if fast else "run_b"
        if self.state == DANCE:
            return "sit_a" if int(now / 0.24) % 2 else "sit_b"
        if self.state == SLEEP:
            if now < self.yawn_until:
                return "yawn"
            return "sleep"
        if self.state == STRETCH:
            return "stretch"
        if self.state == PEEK:
            return "peek"
        if self.state == DRAG:
            return "dangle"
        if self.state in (KNEAD, OVERHEAT):
            # paws tap in lockstep with your keystrokes: each key press flips
            # the frame (key #1 -> a, key #2 -> b, ...). Holding a key keeps
            # that paw pressed down until you release. A brief pause after
            # the last key holds the frame ~1s before settling.
            return "type_a" if (self.mgr.inputs.key_count & 1) else "type_b"
        if self.state == SCROLLPLAY:
            return ("knead_c", "knead_b", "knead_a",
                    "knead_b")[int(now / 0.14) % 4]
        if self.state == CHASE:
            return "run_a" if fast else "run_b"
        if self.state == THINK:
            return "sit_a" if fast else "sit_b"
        if now < self.groom_until:
            return "groom_a" if fast else "groom_b"
        if now < self.blink_until:
            return "blink"
        return "sit_a" if slow else "sit_b"

    def _frame_image(self, name, flip, hot=False):
        key = (name, flip, hot, self.ccfg["pattern"], self.ccfg["palette"],
               self.ccfg.get("custom_body"), self.scale)
        img = self._frame_cache.get(key)
        if img is None:
            fallback = {"yawn": "blink",
                        "groom_a": "sit_a", "groom_b": "sit_a",
                        "knead_c": "knead_b"}
            base = sprites.FRAMES.get(name)
            if base is None:
                base = sprites.FRAMES[fallback.get(name, "sit_a")]
            grid = sprites.apply_pattern(base, self.ccfg["pattern"],
                                         head_only=(name == "peek"))
            pal = sprites.OVERHEAT_PALETTE if hot else self.palette()
            img = sprites.render_frame(grid, pal, self.scale, flip)
            self._frame_cache[key] = img
        return img

    _HELMET_CACHE = {}

    def _helmet_cells(self, name):
        """Camo helmet dome + brim, sitting ON the head crown."""
        cached = CatWindow._HELMET_CACHE.get(name)
        if cached is not None:
            return cached
        g = sprites.FRAMES.get(name)
        if not g:
            CatWindow._HELMET_CACHE[name] = ([], [], [])
            return ([], [], [])
        H = len(g)
        # the "crown" is the first FULL-WIDTH head row (below the ear gap):
        # scan down for the row where the head becomes solid across its width
        crown_y, L, R = None, 4, 21
        for y in range(1, min(12, H)):
            xs = [x for x, c in enumerate(g[y]) if c != "."]
            if not xs:
                continue
            span = max(xs) - min(xs)
            # a wide, mostly-filled row = the top of the skull (not ears)
            filled = sum(1 for c in g[y] if c != ".")
            if span >= 12 and filled >= span - 1:
                crown_y, L, R = y, min(xs), max(xs)
                break
        if crown_y is None:
            CatWindow._HELMET_CACHE[name] = ([], [], [])
            return ([], [], [])
        dome, brim, camo = [], [], []
        cx = (L + R) / 2.0
        half = (R - L) / 2.0
        # dome: 3 rows curving over the crown (rows crown_y-1 .. crown_y+1),
        # narrowing toward the top for a rounded helmet silhouette
        for row_i, dy in enumerate((crown_y - 1, crown_y, crown_y + 1)):
            # curvature: top row inset most, lower rows wider
            inset = (2 - row_i)
            for x in range(int(L + inset), int(R - inset) + 1):
                if 0 <= x < sprites.GRID_W and 0 <= dy < H:
                    dome.append((x, dy))
        # brim: one row below the dome, full head width, slight forward jut
        by = crown_y + 2
        for x in range(L, R + 1):
            if 0 <= x < sprites.GRID_W and 0 <= by < H:
                brim.append((x, by))
        # camo: deterministic sparse patches on the dome
        for (x, y) in dome:
            if ((x * 5 + y * 11) % 4) == 0:
                camo.append((x, y))
        cached = (dome, brim, camo)
        CatWindow._HELMET_CACHE[name] = cached
        return cached

    def _guard_side(self, now=None):
        """0 = torch in right paw looking right, 1 = left. Flips ~4.5s."""
        if now is None:
            now = time.time()
        return int(now / 4.5) % 2

    def _guard_beam_angle(self, now=None):
        """The direction the patrol beam (and the flashlight) points, in
        radians (y-down). Shared by the beam overlay and the torch sprite
        so they always aim the same way. Sweeps an arc, biased outward-and-
        down toward whichever paw currently holds the torch."""
        if now is None:
            now = time.time()
        left = self._guard_side(now) == 1
        base = (math.pi - 0.62) if left else 0.62
        return base + math.sin(now * 0.8) * 0.7 * (-1 if left else 1)

    def _draw_flashlight(self, p, name, s):
        # a chunky handheld flashlight held out at the right FOREPAW,
        # pointing right; the red beam emerges from its lens
        g = sprites.FRAMES.get(name)
        W = sprites.GRID_W
        H = len(g) if g else sprites.GRID_H
        # anchor: rightmost sprite content near the paw line (bottom rows)
        fy = H - 7
        left = self._guard_side() == 1
        edge_x = (W - 1) if not left else 0
        if g:
            found = None
            for y in range(max(0, H - 9), H - 2):
                xs = [x for x, c in enumerate(g[y]) if c != "."]
                if xs:
                    v = max(xs) if not left else min(xs)
                    if found is None:
                        found = v
                    else:
                        found = max(found, v) if not left \
                            else min(found, v)
            if found is not None:
                edge_x = found
        if not left:
            rpaw = min(max(edge_x, 12), W - 6)   # torch extends right
        else:
            rpaw = max(min(edge_x, W - 13), 5)   # torch extends LEFT
        body = QColor("#33373f")
        band = QColor("#20232a")
        headc = QColor("#c8ccd2")            # metal head ring
        lensc = QColor("#fff4be")
        edge = QColor("#15171c")
        # the torch ROTATES to point along the beam. Pivot at the grip
        # (the paw); the 5-cell torch (grip, body×2, head, lens) is drawn
        # along +x in a rotated frame, so it always aims where the beam does
        ang = self._guard_beam_angle()
        px, py = rpaw + 0.5, fy + 1.0        # grip pivot (cell coords)
        p.save()
        aa_was = p.testRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.translate(px * s, py * s)
        p.rotate(math.degrees(ang))
        # local +x = along the beam; cell i center at local x = i*s, the
        # torch is 2 cells tall centred on the axis (y in [-s, +s])
        def cell(i, col):
            p.fillRect(int(i * s - 0.5 * s), int(-s), int(s), int(2 * s), col)
        # warm glow just past the lens, painted first so solids stay clean
        glow = QColor(255, 130, 100); glow.setAlpha(140)
        p.setPen(Qt.NoPen); p.setBrush(glow)
        p.drawEllipse(QPointF(4.6 * s, 0), s * 1.8, s * 1.8)
        # outline behind the barrel for pop
        p.fillRect(int(-0.5 * s - 1), int(-s - 1),
                   int(5 * s + 2), int(2 * s + 2), edge)
        cell(0, band)                        # grip (at the paw)
        cell(1, body)
        cell(2, body)
        cell(3, headc)                       # metal head
        cell(4, lensc)                       # bright lens
        p.setRenderHint(QPainter.Antialiasing, aa_was)
        p.restore()
        # beam origin = the rotated lens centre (cell coords). The overlay
        # adds (+0.5, +1.0) when it reads this, so subtract them here.
        lens_x = px + 4.0 * math.cos(ang)
        lens_y = py + 4.0 * math.sin(ang)
        self._torch_lens = (lens_x - 0.5, lens_y - 1.0)

    def _draw_helmet(self, p, name, s):
        dome, rim, camo = self._helmet_cells(name)
        base = QColor("#5a6348")       # olive drab
        camo_c = QColor("#3f4632")     # darker camo patch
        rim_c = QColor("#40472f")      # brim
        edge = QColor("#2c3122")       # outline
        # outline pass (draw a ring under the dome)
        for (x, y) in dome:
            p.fillRect(x * s - 1, y * s - 1, s + 2, s + 2, edge)
        for (x, y) in dome:
            p.fillRect(x * s, y * s, s, s, base)
        for (x, y) in camo:
            p.fillRect(x * s, y * s, s, s, camo_c)
        for (x, y) in rim:
            p.fillRect(x * s, y * s, s, max(2, s // 2), rim_c)

    _HEADSET_CACHE = {}

    def _headset_cells(self, name):
        cached = CatWindow._HEADSET_CACHE.get(name)
        if cached is not None:
            return cached
        g = sprites.FRAMES.get(name, sprites.FRAMES["sit_a"])
        rows = [y for y, row in enumerate(g)
                if any(c != "." for c in row)]
        top = rows[0] if rows else 1
        cols = [x for y in range(top, min(top + 3, len(g)))
                for x, c in enumerate(g[y]) if c != "."]
        L, R = (min(cols), max(cols)) if cols else (4, 21)
        dark, lite = [], []
        OUT = 1              # nudge cups outward so they clear the eyes
        if L > 8 and R < 17:
            # topmost content is raised paws (dangle/stretch): anchor on
            # the ears at the sides instead, and skip the band — it would
            # cross the raised arms
            side = [y for y, row in enumerate(g)
                    if any(c != "." for x, c in enumerate(row)
                           if x <= 8 or x >= 17)]
            t2 = side[0] if side else top
            sc = [x for y in range(t2, min(t2 + 3, len(g)))
                  for x, c in enumerate(g[y])
                  if c != "." and (x <= 8 or x >= 17)]
            L2, R2 = (min(sc), max(sc)) if sc else (4, 21)
            RIN = 1          # dangle/stretch: right cup 1 closer to the face
            Lcup = [L2 - 3 - OUT, L2 - 2 - OUT, L2 - 1 - OUT]
            Rcup = [R2 + 1 + OUT - RIN, R2 + 2 + OUT - RIN, R2 + 3 + OUT - RIN]
            # keep a 1-cell margin from the sprite edges so the white outline
            # (drawn just outside the cup) never falls off-canvas and breaks.
            # the right side gets an extra cell of margin because the drag
            # mochi-squish compresses the far-right columns and was clipping
            # the right cup's outline on real displays.
            Lcup = [x + max(0, 1 - min(Lcup)) for x in Lcup]
            Rcup = [x + min(0, (sprites.GRID_W - 4) - max(Rcup)) for x in Rcup]
            for cy in range(t2 + 3, t2 + 8):
                for cx in Lcup + Rcup:
                    dark.append((cx, cy))
            lite += [(Lcup[1], t2 + 4), (Rcup[1], t2 + 4),
                     (Lcup[1], t2 + 5), (Rcup[1], t2 + 5)]
            W, H = sprites.GRID_W, sprites.GRID_H
            dark = [(x, y) for (x, y) in dark if 0 <= x < W and 0 <= y < H]
            lite = [(x, y) for (x, y) in lite if 0 <= x < W and 0 <= y < H]
            cached = (dark, lite)
            CatWindow._HEADSET_CACHE[name] = cached
            return cached
        # typing/kneading poses look sideways: far cup tucks behind the
        # head; front-facing poses (dancing) wear both cups fully
        tucked = name.startswith(("type_", "knead_"))
        Wc = sprites.GRID_W
        Rcup = [R + 1 + OUT, R + 2 + OUT, R + 3 + OUT]
        Rcup = [x + min(0, (Wc - 2) - max(Rcup)) for x in Rcup]  # edge margin
        for cy in range(top + 5, top + 10):
            for cx in Rcup:
                dark.append((cx, cy))
        if tucked:
            fc = max(1, L - 1 - OUT)                 # keep off the left edge
            for cy in range(top + 6, top + 10):
                dark.append((fc, cy))
        else:
            Lcup = [L - 3 - OUT, L - 2 - OUT, L - 1 - OUT]
            Lcup = [x + max(0, 1 - min(Lcup)) for x in Lcup]     # edge margin
            for cy in range(top + 5, top + 10):
                for cx in Lcup:
                    dark.append((cx, cy))
            lite += [(Lcup[1], top + 6), (Lcup[1], top + 7)]
        lite += [(Rcup[1], top + 6), (Rcup[1], top + 7)]
        # band arcs between the cups
        mid = (L + R) / 2.0
        for x in range(L - 1, R + 2):
            t = abs(x - mid) / max(1.0, mid - (L - 1))
            y = top + int(round(t * t * 3))
            dark.append((x, y))
            dark.append((x, y + 1))
        lite += [(L, top + 3), (R, top + 3)]
        W, H = sprites.GRID_W, sprites.GRID_H
        dark = [(x, y) for (x, y) in dark if 0 <= x < W and 0 <= y < H]
        lite = [(x, y) for (x, y) in lite if 0 <= x < W and 0 <= y < H]
        cached = (dark, lite)
        CatWindow._HEADSET_CACHE[name] = cached
        return cached

    # Handlebar moustache, in HALF-cell pixels. Tips curl UP — that flare is
    # the whole read; a flat bar under the nose just looks like a smudge.
    # 16 half-cells = 8 cells wide, and it is anchored at col 8, so it spans
    # cols 8..16 exactly. That is not cosmetic: the eyes occupy cols 5-7 and
    # 16-18, so a wider moustache puts its curling tips straight through the
    # corners of both eyes.
    MOUSTACHE = [
        "##............##",
        "###..........###",
        ".####......####.",
        "..############..",
        "...##########...",
        ".....######.....",
    ]

    def _draw_dealer_props(self, p, tx, ty, tw_, th_):
        """🎩 Top hat + moustache, worn only while dealing blackjack.

        Positioned in SPRITE CELL units off the rect the frame was actually
        drawn into — NOT off cat_rect() — so the costume inherits the jump,
        the CHASE bob, the mochi sag and the wobble tilt for free. Anchoring it
        to cat_rect() instead would leave the hat hanging in mid-air every time
        the cat hops to gloat about a hand it just won.

        Cell landmarks in the 26x28 sprite grid: ears rows 2-5, skull top row
        5, eyes rows 8-10, nose rows 10-11. So the brim lands on the ear tips
        and the moustache sits directly under the muzzle, at any sprite scale.

        The crown reaches 4.0 cells ABOVE the sprite — that overhang is exactly
        what the aura pad in _start_cards is buying, and without it the hat gets
        clipped off at the window edge.
        """
        from PySide6.QtGui import QColor
        from PySide6.QtCore import QRectF
        cw = tw_ / sprites.GRID_W
        ch = th_ / sprites.GRID_H

        def cell(cx, cy, w, h, col):
            p.fillRect(QRectF(tx + cx * cw, ty + cy * ch,
                              w * cw + 0.5, h * ch + 0.5), col)

        felt = QColor("#14161c")        # hat body
        sheen = QColor("#2e323c")       # silk highlight down one side
        band = QColor("#b03a3a")        # ribbon
        # A black hat on the near-black blackjack panel would be invisible, and
        # so would a black moustache on a black cat. Everything gets a light rim.
        rim = QColor("#9aa0b0")

        # The BRIM BOTTOM has to land on row 5, and that number is load-bearing.
        # The ears are two separate spikes with a GAP between them (cols 8-15 at
        # row 2), and the skull only goes solid at row 5. Park the brim any
        # higher and you see straight through that gap to the background: the
        # hat visibly floats above the cat's head. Sitting it at 3.5-5.0 closes
        # the gap and leaves the ear tips poking out either side of the crown.
        cell(6.8, -4.0, 10.4, 7.8, rim)         # crown, rimmed
        cell(7.0, -3.8, 10.0, 7.4, felt)
        cell(7.6, -3.4, 1.4, 6.6, sheen)
        cell(7.0, 2.2, 10.0, 1.1, band)         # ribbon
        cell(1.8, 3.35, 19.4, 1.85, rim)        # brim, rimmed, drawn LAST so
        cell(2.0, 3.5, 19.0, 1.5, felt)         # it reads in front of the crown

        # moustache: rim pass first, then the hair, so the rim of one pixel
        # never paints over the fill of its neighbour
        hair = QColor("#1b1d24")
        sx, sy = cw / 2.0, ch / 2.0             # half-cell pixels
        ox = tx + 8.0 * cw                      # cols 8..16 — clear of the eyes
        oy = ty + 10.5 * ch                     # tucked under the nose (row 10)
        for col, grow in ((rim, 1.0), (hair, 0.0)):
            for gy, row in enumerate(self.MOUSTACHE):
                for gx, c in enumerate(row):
                    if c == "#":
                        p.fillRect(QRectF(ox + gx * sx - grow,
                                          oy + gy * sy - grow,
                                          sx + 0.5 + grow * 2,
                                          sy + 0.5 + grow * 2), col)

    # ------------------------------------------------ new-style cat drawing --
    _RUN = ["run_1", "runm_1", "run_2", "runm_2",
            "run_3", "runm_3", "run_4", "runm_4"]
    _WALK = ["walk_1", "walk_2", "walk_3", "walk_4", "walk_5", "walk_6"]
    _WALKU = ["walku_1", "walku_2", "walku_3", "walku_4", "walku_5", "walku_6"]
    _WALKD = ["walkd_1", "walkd_2", "walkd_3", "walkd_4", "walkd_5", "walkd_6"]

    def _wearing_headphones(self):
        return (self.gcfg.get("dance_music", True)
                and self.mgr.music_mode in ("listen", "dance")
                and not self.mgr.cfg["global"].get("guard_mode", False)
                and self.mgr._duck_game is None)

    def _art_face_flip(self):
        """Front poses face the middle of the screen while standing around
        (same rule as the classic cat)."""
        if self.glide_target is not None or self.dragging:
            return False
        if self.state not in (KNEAD, OVERHEAT, IDLE, THINK):
            return False
        if self.mgr.cfg["global"].get("guard_mode", False):
            return False
        scr = (self.screen() or QGuiApplication.primaryScreen()).geometry()
        return (self.x() + self.width() // 2) > (scr.left() + scr.right()) // 2

    def _art_face_in(self):
        """Side poses (sleep, startle) are drawn facing left: on the left
        half of the screen mirror them, so the cat faces into the screen."""
        try:
            scr = self.screen() or QGuiApplication.primaryScreen()
            mid = scr.availableGeometry().center().x()
            return self.mapToGlobal(self.cat_rect().center()).x() < mid
        except Exception:
            return False

    def _art_desk(self, moving):
        """Bongo-style desk: the cat sits at a keyboard and mouse and copies
        you. Left paw hits the keyboard (left/middle/right, from the key you
        pressed); right paw clicks the mouse when you click."""
        if not CAT_ART.has("desk_up") or moving or self.dragging:
            return None
        inp = self.mgr.inputs
        t = time.time()
        # only real typing opens the desk: 3+ key presses in a row (each
        # within a second of the last). Once open it stays while you keep
        # typing or clicking, and closes 2.5 s after the last input.
        if not getattr(self, "_desk_on", False):
            ks = list(inp.key_times)[-3:]
            if (len(ks) == 3 and t - ks[-1] < 1.0
                    and ks[1] - ks[0] < 1.0 and ks[2] - ks[1] < 1.0):
                self._desk_on = True
        if getattr(self, "_desk_on", False):
            busy = self.state in (KNEAD, OVERHEAT) or (
                self.state == IDLE
                and t - max(inp.last_key, inp.last_click) < 2.5)
            if not busy or self.mgr.cfg["global"].get("guard_mode", False):
                self._desk_on = False
        if not getattr(self, "_desk_on", False):
            return None
        clicked = inp.click_held or t - inp.last_click < 0.14
        down = inp.key_held() or t - inp.last_key < 0.12
        name = ("desk_" + (inp.key_zone if down else "up")
                + ("_c" if clicked else ""))
        return name if CAT_ART.has(name) else "desk_up"

    def _art_frame(self, now):
        """(pose, mirrored) for the new-style cat. Mirrored front poses swap
        the tail side; side poses (walk/run) face right, so mirror = left."""
        st = (self.state, self.glide_target is not None,
              getattr(self, "_falling", False), self.dragging)
        if st != getattr(self, "_art_st", None):
            self._art_st, self._art_t0 = st, now
        age = now - self._art_t0
        moving = self.glide_target is not None and self.state != DRAG
        if moving and getattr(self, "_parachute", False):
            return "parachute", False
        if self.state == DRAG or self.dragging:
            # picked up: held by the scruff, curled up
            return ("dangle_l" if CAT_ART.has("dangle_l") else "dangle"), False
        if moving and getattr(self, "_falling", False):
            return "dangle", False
        if self.state == CHASE and getattr(self, "_cj_t0", None) is not None:
            f = (now - self._cj_t0 - self._CJ_CROUCH) / self._CJ_DUR
            return ("jump_1" if f < 0 else "jump_2" if f < 0.8
                    else "jump_3" if f < 0.92 else "jump_4"), self.flip
        if self.state == CHASE and getattr(self, "_chase_drop", False):
            return "dangle", False                # dropping to the floor
        if (getattr(self, "_jet", False) and (moving or self.state == CHASE)
                and CAT_ART.has("jet_1")):
            # jetpack flight: flames flicker; engines cut just before landing
            gt = self.glide_target
            if gt is not None and math.hypot(gt.x() - self.x(), gt.y() - self.y()) < 30:
                return "jet_0", False
            return ("jet_1", "jet_2", "jet_3", "jet_2")[int(now / 0.07) % 4], False
        if (now < self.startle_until and self.state == IDLE and not moving
                and CAT_ART.has("startle")):
            return "startle", self._art_face_in()  # jolted: wide eyes, mouth open
        desk = self._art_desk(moving)
        if desk:
            return desk, False
        # Direction of travel from the window's ACTUAL motion (works for every
        # kind of movement: glides, chasing the cursor, perch trips). Mostly
        # vertical travel uses the jump poses (airborne on the way, a landing
        # on arrival); the side-view walk/run is only for sideways travel.
        px_, py_, pt_ = getattr(self, "_art_pos", (self.x(), self.y(), now))
        dt_ = max(1e-3, now - pt_)
        vx = (self.x() - px_) / dt_
        vy = (self.y() - py_) / dt_
        self._art_pos = (self.x(), self.y(), now)
        if math.hypot(vx, vy) > 4000:           # a teleport, not travel
            vx = vy = 0.0
        svx, svy = getattr(self, "_art_vel", (0.0, 0.0))
        svx += (vx - svx) * 0.35
        svy += (vy - svy) * 0.35
        self._art_vel = (svx, svy)
        travelling = (moving or self.state == CHASE) and not self.dragging
        gdx = svx
        vert = False
        if travelling and math.hypot(svx, svy) > 40:
            was = getattr(self, "_art_vert", None) is not None
            # hysteresis so a diagonal doesn't flicker between poses
            vert = abs(svy) > (0.9 if was else 1.3) * abs(svx)
        if vert:
            self._art_vert = (now, svx)
        elif getattr(self, "_art_vert", None):
            t_end, _dx = self._art_vert
            if now - t_end > 0.12:              # vertical travel just ended
                self._art_vert = None
            else:
                vert = True                     # ride out tiny wobbles
                gdx = _dx
        if vert:
            # walking up = seen from behind, walking down = facing us;
            # the legs follow the distance travelled so the paws never slide
            up = svy < 0 if abs(svy) > 1 else getattr(self, "_art_up", True)
            self._art_up = up
            cyc = self._WALKU if up else self._WALKD
            if not CAT_ART.has(cyc[0]):
                return "jump_2", gdx < 0
            sit_px = CAT_ART.sit_h * self._art_k() * self.grow
            stride = max(8.0, 0.6 * sit_px)
            i = int(getattr(self, "_move_dist", 0.0)
                    / (stride / len(cyc))) % len(cyc)
            return cyc[i], (gdx < 0) if up else False
        if moving or self.state == CHASE:
            fast = (self.state == CHASE
                    or getattr(self, "glide_speed", 1100) > 600)
            sit_px = CAT_ART.sit_h * self._art_k() * self.grow
            cyc, per = ((self._RUN, 1.09) if fast else (self._WALK, 0.54))
            stride = max(8.0, per * sit_px)
            i = int(getattr(self, "_move_dist", 0.0)
                    / (stride / len(cyc))) % len(cyc)
            return cyc[i], bool(self.flip)
        if self.duck_gunner:
            cur = QCursor.pos()
            return "blaster", cur.x() < self.mapToGlobal(
                self.cat_rect().center()).x()
        if getattr(self, "cards_watching", False):
            return "dealer", False
        face = self._art_face_flip()
        if self.state == DANCE:
            if self._wearing_headphones():
                return "headphones", face
            return ("sit_a" if int(now / 0.24) % 2 else "sit_b"), face
        if self.state == SLEEP:
            if now < self.yawn_until:
                return "yawn", False
            # face the middle of the screen, decided once when it lies down:
            # carrying it along on a window must not flip it in its sleep
            if getattr(self, "_sleep_side_t0", None) != self._art_t0:
                self._sleep_side_t0 = self._art_t0
                self._sleep_side = self._art_face_in()
            side = self._sleep_side
            if now - max(self._art_t0, self.yawn_until) < 0.45:
                return "lie_mid", side
            return "sleep", side
        if self.state == STRETCH:
            return ("stretch_mid" if age < 0.28 else "stretch"), False
        if self.state == PEEK:
            return "peek", False
        if self.state in (KNEAD, OVERHEAT):
            if CAT_ART.has("desk_up"):            # a key or two: no desk yet
                return "sit_a", face
            return ("type_a" if (self.mgr.inputs.key_count & 1)
                    else "type_b"), face
        if self.state == SCROLLPLAY:
            return ("scroll_3", "scroll_2", "scroll_1",
                    "scroll_2")[int(now / 0.14) % 4], False
        if self.mgr.cfg["global"].get("guard_mode", False):
            return "guard", self._guard_side() == 1
        if now < self.groom_until:
            return ("groom" if int(now / 0.36) % 2 else "groom_b"), face
        if now < self.jump_until:
            if self.jump_until != getattr(self, "_art_jend", None):
                self._art_jend, self._art_j0 = self.jump_until, now
            dur = max(0.2, self.jump_until - self._art_j0)
            f = (now - self._art_j0) / dur
            return ("jump_1" if f < 0.18 else "jump_2" if f < 0.68
                    else "jump_3" if f < 0.84 else "jump_4"), face
        if now < self.blink_until:
            if self.blink_until != getattr(self, "_art_bend", None):
                self._art_bend, self._art_b0 = self.blink_until, now
            f = (now - self._art_b0) / max(0.05, self.blink_until - self._art_b0)
            return ("blink" if 0.25 <= f < 0.75 else "blink_half"), face
        if self._wearing_headphones():
            return "headphones", face
        if self.state == THINK:
            return "sit_a", face
        return ("sit_b" if int(now / 0.36) % 11 == 0 else "sit_a"), face

    def _art_gaze(self, now):
        """Where the pupils look, -1..1 on each axis (eased)."""
        power = (self.index == 0
                 and (self.mgr.ai_busy or self.mgr.guide_active
                      or (self.mgr._ask_box is not None
                          and self.mgr._ask_box.isVisible())))
        if self.state == THINK and not power:
            tx, ty = -0.6, -1.0
        elif self.state == SCROLLPLAY:
            tx, ty = -1.0, 0.9                     # down at the roll
        elif self.mgr.cfg["global"].get("guard_mode", False):
            left = self._guard_side() == 1
            tx = (-0.8 if left else 0.8) + math.sin(now * 1.7) * 0.3
            ty = 0.3
        else:
            cur = QCursor.pos()
            try:                                   # look from the head, not
                c = self.mapToGlobal(self._art_head_rect().center())  # the body
            except Exception:
                c = self.mapToGlobal(self.cat_rect().center())
            ang = math.atan2(cur.y() - c.y(), cur.x() - c.x())
            f = min(1.0, self._dist_to_cursor(cur) / 260.0)
            tx, ty = math.cos(ang) * f, math.sin(ang) * f
        gx, gy = getattr(self, "_art_gaze_xy", (0.0, 0.0))
        gx += (tx - gx) * 0.22
        gy += (ty - gy) * 0.22
        self._art_gaze_xy = (gx, gy)
        return gx, gy, power

    def _art_head_rect(self):
        """Petting zone: the head of whichever pose is showing."""
        name, flip = getattr(self, "_art_shown", ("sit_a", False))
        f = CAT_ART.frames.get(name) or CAT_ART.frames["sit_a"]
        k = self._art_k() * self.grow
        px, py = CAT_ART.place(name, flip)
        x0, y0, x1, y1 = f["head"]
        if flip:
            x0, x1 = f["w"] - x1, f["w"] - x0
        r = self.cat_rect()
        return QRect(int(r.left() + (px + x0) * k), int(r.top() + (py + y0) * k),
                     int((x1 - x0) * k), int((y1 - y0) * k))

    def _paint_art(self, p, now):
        name, flip = self._art_frame(now)
        if not CAT_ART.has(name):
            name = "sit_a"
        self._art_shown = (name, flip)
        # Render at the screen's REAL pixel size (Windows display scaling,
        # 'big' mode included) so the art is shown 1:1 and stays sharp.
        dpr = max(1.0, float(self.devicePixelRatioF()))
        k = self._art_k() * self.grow * dpr      # physical px per art px
        if 0.93 < k < 1.07:
            k = 1.0                              # within a hair of 1:1: use the art as-is
        g = 1.0 / dpr                            # image px -> window px
        hot = self.state == OVERHEAT
        img, eyes = CAT_ART.scaled(name, k, flip, hot)
        if eyes:
            nx, ny, power = self._art_gaze(now)
            # one whole-pixel step shared by both eyes: rounding each pupil
            # on its own let one move a moment before the other
            sx = round(nx * sum(e[10] for e in eyes) / len(eyes))
            sy = round(ny * sum(e[11] for e in eyes) / len(eyes))
            img = img.copy()
            ip = QPainter(img)
            for (fx, fy, fill, wx, wy, white, inner, pupil,
                 rx, ry, mx, my) in eyes:
                ip.drawImage(QPointF(round(fx), round(fy)), fill)   # fur
                pup = pupil
                if power:                           # all-seeing blue glow
                    pup = pupil.copy()
                    gp = QPainter(pup)
                    gp.setCompositionMode(QPainter.CompositionMode_SourceAtop)
                    glow = QColor("#3ec8ff")
                    glow.setAlphaF(max(0.0, min(1.0, 0.45 + 0.2 * math.sin(now * 6.0))))
                    gp.fillRect(pup.rect(), glow)
                    gp.end()
                # pupil, clipped to the eye-white, then the white on top of fur
                lay = QImage(inner.size(), QImage.Format_ARGB32_Premultiplied)
                lay.fill(Qt.transparent)
                lp = QPainter(lay)
                lp.drawImage(0, 0, inner)
                lp.setCompositionMode(QPainter.CompositionMode_SourceIn)
                lp.drawImage(QPointF(round(rx) + sx, round(ry) + sy), pup)
                lp.end()
                eye = white.copy()
                ep = QPainter(eye)
                ep.drawImage(0, 0, lay)
                ep.end()
                ip.drawImage(QPointF(round(wx), round(wy)), eye)
            ip.end()
        f = CAT_ART.frames[name]
        px, py = CAT_ART.place(name, flip)
        r = self.cat_rect()
        w, h = img.width() * g, img.height() * g
        x = r.left() + px * k * g
        y = r.top() + py * k * g
        hanging = (name in ("dangle", "dangle_l")
                   and (self.dragging or self.state == DRAG))
        grab = f.get("grab") if hanging else None
        if hanging and not grab:
            y = r.top() + 6 * k * g               # hang from the raised paws
        anchor = f["w"] - 1 - f["cx"] if flip else f["cx"]
        cx = x + anchor * k * g                   # the pose's centre line
        bottom = y + h                            # feet on the floor line
        if self.mochi > 1.02 and not grab:        # mochi: sag from the paws
            h *= self.mochi
            w /= self.mochi ** 0.5
        elif self.state == DANCE:                 # groove: bounce + sway
            sq = 0.955 + 0.045 * math.sin(now * 2 * math.pi * 1.9)
            h *= sq
            w *= 1.0 + 0.05 * (1.0 - sq)
            cx += math.sin(now * 2 * math.pi * 0.95) * self.scale * 0.8
        if not hanging:
            y = bottom - h
        lift = 0.0
        if name in self._RUN:                     # small bob while running
            ph = getattr(self, "_move_dist", 0.0) / max(
                1.0, 1.09 * CAT_ART.sit_h * k * g) * 4 * math.pi
            lift = abs(math.sin(ph)) * 10 * k * g
        if name == "startle":                     # one little hop, no wiggle
            fs = (now - getattr(self, "_startle_t0", 0.0)) / 0.32
            if 0.0 <= fs < 1.0:
                lift = math.sin(math.pi * fs) * 22 * k * g
        if name.startswith("jet_"):               # hovering bob
            lift = math.sin(now * 7.0) * 5 * k * g
        if name == "jump_2" and now < self.jump_until:   # airborne: up and down
            j0 = getattr(self, "_art_j0", now)
            fj = (now - j0) / max(0.2, self.jump_until - j0)
            lift = math.sin(max(0.0, min(1.0, (fj - 0.18) / 0.5))
                            * math.pi) * 45 * k * g
        y -= lift
        # never poke out of the window top: shrink (feet planted) instead
        if y < 2 and h > 0 and not hanging:
            fit = max(0.4, (y + h - 2) / h)
            if fit < 1.0:
                bot = y + h
                w, h = w * fit, h * fit
                y = bot - h
        x = cx - w * (anchor / max(1, f["w"]))
        if grab:                                  # held by the scruff: that
            gx = (f["w"] - 1 - grab[0]) if flip else grab[0]   # spot sits
            x = self.width() / 2 - gx * k * g     # right under the pointer
            y = TOP_MARGIN + 10 * k * g - grab[1] * k * g
        # land on whole screen pixels so nothing gets resampled
        x, y = round(x * dpr) / dpr, round(y * dpr) / dpr
        exact = abs(w - img.width() * g) < 0.01 and abs(h - img.height() * g) < 0.01
        p.save()
        tilt = 0.0
        if grab:                                  # swings from the scruff
            tilt = math.degrees(getattr(self, "_sw_th", 0.0))
        elif self.wobble > 0.5:
            tilt += math.sin(now * 18) * self.wobble
        if name == "parachute":                   # gentle pendulum swing
            tilt += math.sin(now * 2.0) * 5.0
        want_jt = 0.0
        if name.startswith("jet_") and self.glide_target is not None:
            # lean into the flight: straight up = upright, sideways = tilted
            ddx = self.glide_target.x() - self.x()
            ddy = self.glide_target.y() - self.y()
            if abs(ddx) + abs(ddy) > 1:
                want_jt = 40.0 * ddx / (abs(ddx) + abs(ddy))
        jt = getattr(self, "_jet_tilt", 0.0)
        jt += (want_jt - jt) * 0.15
        self._jet_tilt = jt if name.startswith("jet_") else 0.0
        if name.startswith("jet_"):
            tilt += jt
        if abs(tilt) > 0.3:
            if grab:                              # pivot = the scruff itself
                pc = QPointF(x + gx * k * g, y + grab[1] * k * g)
            else:
                pc = QPointF(x + w / 2, y + (h * 0.1 if name == "parachute"
                                             else h / 2))
            p.translate(pc)
            p.rotate(tilt)
            p.translate(-pc)
        self._draw_super_aura(p, int(x), int(y), int(w), int(h))
        if exact and abs(tilt) <= 0.3:
            img.setDevicePixelRatio(dpr)
            p.drawImage(QPointF(x, y), img)      # 1:1, crisp
        else:
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.drawImage(QRectF(x, y, w, h), img)
        sx, sy = w / max(1, f["w"]), h / max(1, f["h"])
        if name.startswith("desk_") and name.endswith("_c") and "mouse" in f:
            mx, my = f["mouse"]
            p.save()
            p.setRenderHint(QPainter.Antialiasing, True)
            pen = QPen(QColor(255, 255, 255, 235), max(1.5, 4 * sx))
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            ox, oy = x + (mx + 30) * sx, y + (my - 26) * sy
            for ang in (-60, -25, 10):            # little "click!" lines
                a = math.radians(ang)
                p.drawLine(QPointF(ox + math.cos(a) * 6 * sx, oy + math.sin(a) * 6 * sy),
                           QPointF(ox + math.cos(a) * 20 * sx, oy + math.sin(a) * 20 * sy))
            p.restore()
        if name.startswith("scroll_") and "strip" in f:
            self._paint_art_paper(p, now, f, flip, x, y, sx, sy)
        if name == "guard" and "lens" in f:       # beam origin for the torch
            lx, ly = f["lens"]
            if flip:
                lx = f["w"] - 1 - lx
            self._torch_px = (int(x + lx * sx), int(y + ly * sy))
        else:
            self._torch_px = None
        p.restore()

    def _paint_art_paper(self, p, now, f, flip, x, y, sx, sy):
        """The paper strip keeps unspooling below the drawn one as you
        scroll: same white, soft shade, perforations and a torn end."""
        x0, x1, yb = f["strip"]
        if flip:
            x0, x1 = f["w"] - x1, f["w"] - x0
        left, right = x + x0 * sx, x + x1 * sx
        top = y + yb * sy - 1
        extra = min(int(self.mgr.inputs.scroll_accum) * 2,
                    self.height() - top - 6)
        if extra <= 2:
            return
        sway = math.sin(now * 2.2) * min(3.0, sx * 6)
        wd = right - left
        edge = QColor("#4c3a2c")
        paper = QColor("#fbfaf5")
        shade = QColor("#e6dfd0")
        seg = max(6.0, wd * 0.9)
        p.setPen(Qt.NoPen)
        yy, i = top, 0
        while yy < top + extra:
            hh = min(seg, top + extra - yy)
            off = sway * (yy - top) / max(extra, 1)
            p.fillRect(QRectF(left - 1.5 + off, yy, wd + 3, hh), edge)
            p.fillRect(QRectF(left + off, yy, wd, hh), paper)
            p.fillRect(QRectF(right - wd * 0.18 + off, yy, wd * 0.18, hh), shade)
            if i > 0:
                p.fillRect(QRectF(left + wd * 0.1 + off, yy, wd * 0.8, 1), shade)
            yy += seg
            i += 1
        endy = top + extra
        off = sway
        tooth = max(2.0, wd / 6)
        tx_, kk = left + off, 0
        while tx_ < right + off:
            th = tooth if kk % 2 == 0 else tooth * 1.8
            p.fillRect(QRectF(tx_, endy, tooth, th), edge)
            p.fillRect(QRectF(tx_, endy, tooth, max(1.0, th - 1.5)),
                       paper if kk % 2 else shade)
            tx_ += tooth
            kk += 1

    def _draw_super_aura(self, p, tx, ty, tw_, th_):
        """⚡ SUPER CAT flame aura behind the sprite box (tx, ty, tw_, th_)."""
        if not (self.duck_gunner and getattr(self, "duck_super", False)):
            return
        if True:
            nowt = time.time()
            W, Hh = self.width(), self.height()
            cxa = tx + tw_ // 2
            baseline = ty + th_                        # root at the feet
            tip_top = 2                                # rise to the window top
            flame_h = max(8, baseline - tip_top)
            span = min(int(tw_ * 1.7), W - 8)          # width of the flame fan
            clampx = lambda x: max(3, min(W - 3, x))
            p.save()
            p.setPen(Qt.NoPen)
            # flame tongues
            tongues = 11
            for i in range(tongues):
                f = i / (tongues - 1)                  # 0..1 across the fan
                bx = cxa + int((f - 0.5) * span)
                peak = 0.60 + 0.40 * (1.0 - abs(f - 0.5) * 2)   # center tallest
                wob = math.sin(nowt * 6.5 + i * 1.7)
                h = flame_h * peak * (0.80 + 0.20 *
                                      (0.5 + 0.5 * math.sin(nowt * 5.0 + i)))
                h = max(10, h)
                steps = 9
                for sidx in range(steps):
                    t = sidx / (steps - 1)             # base 0 → tip 1
                    y = int(baseline - t * h)
                    sway = (wob * 0.5 +
                            math.sin(nowt * 8 + i + t * 3.2) * 0.5) \
                        * tw_ * 0.16 * t               # tips wander most
                    x = clampx(int(bx + sway))
                    rad = max(1, int(tw_ * 0.15 * (1.0 - t) ** 0.65))
                    if t < 0.28:
                        col = QColor(210, 238, 255, 165)   # white-hot core
                    elif t < 0.62:
                        col = QColor(80, 180, 255, int(150 * (1 - t)))
                    else:
                        col = QColor(45, 135, 250, int(120 * (1 - t)))
                    p.setBrush(col)
                    p.drawEllipse(QPoint(x, y), rad, int(rad * 1.7))
            # white embers sparkling upward within the flames
            for i in range(12):
                ph = (nowt * 1.4 + i * 0.31) % 1.0
                ex = clampx(cxa + int(math.sin(i * 1.9 + nowt * 2.6)
                                      * span * 0.5))
                ey = max(2, int(baseline - ph * flame_h))
                a = int(220 * (1.0 - ph))
                sz = 3 if i % 3 == 0 else 2
                p.fillRect(ex, ey, sz, sz, QColor(228, 242, 255, a))
            # occasional electric crackle (short jagged bolt in the flame)
            if int(nowt * 8) % 5 == 0:
                p.setPen(QPen(QColor(190, 230, 255, 210), 2))
                zx = clampx(cxa + int(math.sin(nowt * 13) * span * 0.35))
                zy = tip_top + int(flame_h * 0.12)
                for k in range(4):
                    nx = clampx(zx + (11 if k % 2 else -11))
                    ny = min(Hh - 2, zy + int(flame_h * 0.16))
                    p.drawLine(zx, zy, nx, ny)
                    zx, zy = nx, ny
                p.setPen(Qt.NoPen)
            p.restore()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        now = time.time()
        s = self.scale

        if self._new_art():
            r = self.cat_rect()
            self._paint_art(p, now)
        else:
            name = self._frame_name()
            hot = (self.state == OVERHEAT)
            # face the CENTER of the screen while typing AND while just standing
            # around (idle/thinking): cat on the right half looks left, cat on
            # the left half looks right (art faces left by default, so flip when
            # the cat is on the LEFT half). Only while standing still — a cat
            # mid-walk would visibly pop-flip crossing the middle — and never on
            # guard duty (the helmet/flashlight overlays aren't mirrored).
            face_flip = False
            flip_state = (self.state in (KNEAD, OVERHEAT)
                          or (self.state in (IDLE, THINK)
                              and self.glide_target is None
                              and not self.dragging
                              and not self.mgr.cfg["global"].get(
                                  "guard_mode", False)))
            if flip_state:
                scr = (self.screen() or QGuiApplication.primaryScreen()).geometry()
                cat_cx = self.x() + self.width() // 2
                screen_mid = (scr.left() + scr.right()) // 2
                face_flip = cat_cx < screen_mid       # left half → face right
            img = self._frame_image(name, face_flip, hot).copy()

            # headphones: music app playing = worn while dancing; browser
            # audio = worn quietly on whatever the cat is doing
            wearing = (self.gcfg.get("dance_music", True)
                       and self.mgr.music_mode in ("listen", "dance")
                       and not self.mgr.cfg["global"].get("guard_mode", False)
                       and self.mgr._duck_game is None)
            if wearing:
                hp = QPainter(img)
                dkc = QColor("#2a2a33")
                ltc = QColor("#7d7d94")
                whc = QColor("#ffffff")           # matches the cat-body outline
                # NOTE: the base sprite is never mirrored (facing is shown by
                # the run tilt), so the headset must not mirror either
                dcells, lcells = self._headset_cells(name)
                if face_flip:                      # frame is mirrored → mirror cups
                    W0 = sprites.GRID_W - 1
                    dcells = [(W0 - hx, hy) for (hx, hy) in dcells]
                    lcells = [(W0 - hx, hy) for (hx, hy) in lcells]
                # white outline ONLY on the small outer edge of each cup (the bit
                # that sticks out into the background) — never the band. The band
                # is a short 2-cell-tall arc; the cups are tall (4-5 cell) vertical
                # runs, so we outline only cells that sit in a tall column.
                solid = set(dcells) | set(lcells)
                W, H = sprites.GRID_W, sprites.GRID_H
                col_h = {}
                for (hx, hy) in dcells:
                    col_h[hx] = col_h.get(hx, 0) + 1
                xs = [x for x, _ in dcells]
                midx = (min(xs) + max(xs)) / 2.0 if xs else W / 2.0
                halo = set()
                for (hx, hy) in dcells:
                    if col_h.get(hx, 0) < 4:
                        continue                 # band cell -> no outline
                    out = -1 if hx < midx else 1
                    if (hx + out, hy) in solid:
                        continue                 # inner column -> not an edge
                    for nb in ((hx + out, hy),           # outer face
                               (hx, hy - 1), (hx, hy + 1),        # top/bottom cap
                               (hx + out, hy - 1), (hx + out, hy + 1)):  # corners
                        if nb not in solid and 0 <= nb[0] < W and 0 <= nb[1] < H:
                            halo.add(nb)
                # no outline in the typing/kneading (side) poses — it caused
                # rendering trouble there; just draw the cups cleanly
                if not name.startswith(("type_", "knead_")):
                    for (hx, hy) in halo:
                        hp.fillRect(hx * s, hy * s, s, s, whc)
                for (hx, hy) in dcells:
                    hp.fillRect(hx * s, hy * s, s, s, dkc)
                for (hx, hy) in lcells:
                    hp.fillRect(hx * s, hy * s, s, s, ltc)
                hp.end()

            # guard mode: tactical helmet on the head + flashlight in paw
            if self.mgr.cfg["global"].get("guard_mode", False):
                gp = QPainter(img)
                self._draw_helmet(gp, name, s)
                self._draw_flashlight(gp, name, s)
                gp.end()

            eyes = sprites.EYE_CELLS.get(name)
            if eyes:
                if face_flip:                      # frame mirrored → mirror eyes
                    W0 = sprites.GRID_W - 1
                    eyes = [(W0 - sprites.EYE_W + 1 - ex, ey) for (ex, ey) in eyes]
                guarding = self.mgr.cfg["global"].get("guard_mode", False)
                power = (self.index == 0
                         and (self.mgr.ai_busy
                              or self.mgr.guide_active
                              or (self.mgr._ask_box is not None
                                  and self.mgr._ask_box.isVisible())))
                if self.state == THINK and not power:
                    offx, offy = -s // 3, -s // 2
                elif self.state == SCROLLPLAY:
                    offx, offy = -(s * 3) // 4, (s * 3) // 4
                elif guarding:
                    # patrol gaze: look toward the side the torch points,
                    # with a slow scanning drift
                    left_side = self._guard_side() == 1
                    drift = math.sin(now * 1.7) * (s * 0.3)
                    offx = int((-1 if left_side else 1) * (s * 0.7) + drift)
                    offy = s // 4
                else:
                    cur = QCursor.pos()
                    c = self.mapToGlobal(self.cat_rect().center())
                    ang = math.atan2(cur.y() - c.y(), cur.x() - c.x())
                    f = min(1.0, self._dist_to_cursor(cur) / 300)
                    offx = int(round(math.cos(ang) * f * (s * 0.75)))
                    offy = int(round(math.sin(ang) * f * (s * 0.75)))
                pal = (sprites.OVERHEAT_PALETTE if self.state == OVERHEAT
                       else self.palette())
                pc = QColor(pal["P"])
                ew_x, ew_y = sprites.EYE_W * s, sprites.EYE_H * s
                pw = 2 * s                     # pupil size (px)
                pp = QPainter(img)
                if power:
                    # all-seeing mode: glowing blue eyes while the brain works
                    pc = QColor("#3ec8ff")
                    pulse = 0.38 + 0.26 * math.sin(now * 6.0)
                    halo = QColor("#56d9ff")
                    halo.setAlphaF(max(0.0, min(1.0, pulse)))
                    pp.setPen(Qt.NoPen)
                    pp.setBrush(halo)
                    grid = sprites.FRAMES.get(name)
                    tint = QColor("#b8ecff")
                    for (ex, ey) in eyes:
                        cxp = ex * s + ew_x / 2.0
                        cyp = ey * s + ew_y / 2.0
                        pp.drawEllipse(QPointF(cxp, cyp),
                                       ew_x * 1.15, ew_y * 1.15)
                    if grid:
                        W0 = sprites.GRID_W - 1
                        for gy, row in enumerate(grid):
                            for gx, c in enumerate(row):
                                if c == "E":
                                    dx = (W0 - gx) if face_flip else gx
                                    pp.fillRect(dx * s, gy * s, s, s, tint)
                for (ex, ey) in eyes:
                    bx, by = ex * s, ey * s
                    px = max(bx, min(bx + offx + (ew_x - pw) // 2, bx + ew_x - pw))
                    py = max(by, min(by + offy + (ew_y - pw) // 2, by + ew_y - pw))
                    pp.fillRect(px, py, pw, pw, pc)
                    if power:                  # white spark in the pupil core
                        pp.fillRect(px + pw // 4, py + pw // 4,
                                    max(1, pw // 3), max(1, pw // 3),
                                    QColor("#f2ffff"))
                if guarding or self.duck_gunner:
                    # ANGRY scowl: thick brow bars sitting ABOVE the eyes, inner
                    # ends dipping toward the nose (a hard \  / shape) without
                    # covering the pupils. Mirror-correct via eye x.
                    brow = QColor("#1e150e")
                    bw = sprites.EYE_W + 2          # a bit wider than the eye
                    xs = [ex for (ex, ey) in eyes]
                    left_ex = min(xs) if xs else 0
                    for (ex, ey) in eyes:
                        is_left_eye = (ex == left_ex)
                        for k in range(bw):
                            # outer edge high, inner edge (toward nose) lower
                            step = k if is_left_eye else (bw - 1 - k)
                            bx = (ex - 1 + k) * s
                            # base ~2 cells above the eye so brows sit on the brow
                            # ridge, not on the eyeball
                            by = int((ey - 1.9) * s) + step * (s * 2 // 3)
                            pp.fillRect(bx, by, s, int(s * 1.25), brow)
                pp.end()

            jy = 0
            if now < self.jump_until:
                t = (self.jump_until - now) / 1.2
                jy = -int(abs(math.sin(t * math.pi * 3)) * 18)
            if self.state == CHASE or self.glide_target is not None:
                jy -= int(abs(math.sin(now * 11)) * max(4, self.scale))

            r = self.cat_rect()

            p.save()
            tilt = 0.0
            if self.wobble > 0.5:
                tilt += math.sin(now * 18) * self.wobble
            if getattr(self, "_parachute", False) and self.glide_target is not None:
                # ☂ gentle pendulum swing under the canopy
                tilt += math.sin(now * 2.0) * 6.0
            elif self.state == CHASE or self.glide_target is not None:
                tilt += -9.0 if self.flip else 9.0
            if abs(tilt) > 0.3:
                p.translate(r.center())
                p.rotate(tilt)
                p.translate(-r.center())
            tw_, th_ = r.width(), r.height()
            tx, ty = r.left(), r.top() + jy
            if self.mochi > 1.02:                # mochi: sag down from the paws
                m = self.mochi
                th_ = int(r.height() * m)
                tw_ = int(r.width() / (m ** 0.5))
                tx = r.center().x() - tw_ // 2
                ty = r.top() + jy
            elif self.state == DANCE:            # groove: bounce + sway
                ph = math.sin(time.time() * 2 * math.pi * 1.9)
                th_ = int(r.height() * (0.955 + 0.045 * ph))
                tw_ = int(r.width() * (1.0 + 0.05 * (1.0 - th_ / r.height())))
                tx = r.center().x() - tw_ // 2 \
                    + int(math.sin(time.time() * 2 * math.pi * 0.95) * s * 0.8)
                ty = r.top() + jy + (r.height() - th_)
            elif self.state == STRETCH:          # reach up: taller, feet planted
                th_ = int(r.height() * 1.14)
                tw_ = int(r.width() * 0.96)
                tx = r.center().x() - tw_ // 2
                ty = r.top() + jy + (r.height() - th_)
            # ⚡ SUPER CAT aura (duck-hunt 15-streak): a big Super-Saiyan-Blue
            # "gas fire" — upward-licking electric-blue flame tongues, white-hot
            # at the base fading to blue at the tips, taller in the middle so the
            # fire peaks over the cat's head, with white embers sparkling upward
            # and the odd electric crackle. Roots at the feet and fills the whole
            # (enlarged) window; every point is clamped inside it, so nothing gets
            # cut off. The window is grown while super is active (see _set_aura_pad).
            self._draw_super_aura(p, tx, ty, tw_, th_)
            p.drawImage(QRect(tx, ty, tw_, th_), img)
            # 🎩 dealer costume — INSIDE the save/restore, so the hat and moustache
            # rotate with the wobble tilt exactly like the sprite they sit on.
            if getattr(self, "cards_watching", False):
                self._draw_dealer_props(p, tx, ty, tw_, th_)
            p.restore()

            # 🔫 duck-hunt blaster: drawn in screen space, pivoting at the cat's
            # paw and pointing at the cursor (where you're about to shoot).
            if self.duck_gunner:
                cur = QCursor.pos()
                paw = self.mapToGlobal(self.cat_rect().center())
                paw_local = self.cat_rect().center()
                ang = math.atan2(cur.y() - paw.y(), cur.x() - paw.x())
                p.save()
                # pivot well out to the RIGHT of the body so the gun is clearly
                # in front of the cat, not overlapping it
                p.translate(paw_local.x() + int(s * 7.5),
                            paw_local.y() + int(s * 2.5))
                p.rotate(math.degrees(ang))
                gun = QColor("#3a3f47")
                barrel = QColor("#2a2e34")
                tip = QColor("#e8912e")
                # body sits at the pivot; barrel extends along +x (toward cursor)
                p.fillRect(-s * 2, -s, s * 4, s * 2, gun)            # body
                p.fillRect(s * 2, -(s // 2), s * 6, s, barrel)       # barrel
                p.fillRect(s * 8, -(s // 2), s, s, tip)              # muzzle
                p.fillRect(-s, s, s * 2, int(s * 1.8), gun)          # grip
                p.restore()

            # ☂ parachute canopy: drawn level (unrotated) above the cat, so the
            # cat pendulums beneath it. Drawn AFTER restore so the swing tilt
            # doesn't rotate the canopy.
            if getattr(self, "_parachute", False) and self.glide_target is not None:
                self._draw_parachute(p, now)

            # paper roll + unrolling strip — chunky pixel-art style, ON TOP
            if self.state == SCROLLPLAY:
                rx, ry = sprites.SCROLL_ROLL
                cx = r.left() + int((rx + 1.4) * s * self.grow)
                cy = r.top() + int((ry - 2.6) * s * self.grow)
                rr = int(s * 2.4)
                px = max(2, s // 2)              # paper "pixel" size
                paper = QColor("#fbfaf5")
                shade = QColor("#e3ddcf")
                edge = QColor("#4c463e")
                core = QColor("#b8b0a0")
                hole = QColor("#8d8577")
                p.setRenderHint(QPainter.Antialiasing, False)
                p.setPen(Qt.NoPen)
                w2 = int(s * 1.8)
                ln = min(int(self.mgr.inputs.scroll_accum) * 2 + 5 * s,
                         self.height() - cy - rr - 6)
                sway = math.sin(now * 2.2) * min(3.0, s * 0.4)
                top = cy + rr - px               # strip starts under the roll
                if ln > px * 2:
                    seg_h = px * 3               # TP squares
                    y = top
                    i = 0
                    while y < top + ln:
                        h = min(seg_h, top + ln - y)
                        off = int(sway * (y - top) / max(ln, 1) * 2)
                        # outline block then paper block inside = crisp border
                        p.fillRect(cx - w2 - px + off, y, (w2 + px) * 2, h,
                                   edge)
                        p.fillRect(cx - w2 + off, y, w2 * 2, h, paper)
                        # right-side shading strip for depth
                        p.fillRect(cx + w2 - px + off, y, px, h, shade)
                        # perforation dashes between squares
                        if i > 0:
                            for dx in range(-w2 + px, w2 - px, px * 2):
                                p.fillRect(cx + dx + off, y, px,
                                           max(1, px // 2), shade)
                        y += seg_h
                        i += 1
                    # torn end: staggered pixel teeth
                    endy = top + ln
                    off = int(sway * 2)
                    tooth = px
                    tx = cx - w2 + off
                    k = 0
                    while tx < cx + w2 + off:
                        th = tooth if (k % 2 == 0) else tooth * 2
                        p.fillRect(int(tx), endy, tooth, th, edge)
                        p.fillRect(int(tx), endy, tooth, max(1, th - px // 2),
                                   paper if k % 2 else shade)
                        tx += tooth
                        k += 1
                # the roll: pixel cylinder with outline, sheet wrap + core
                p.fillRect(cx - rr - px, cy - rr - px, (rr + px) * 2,
                           (rr + px) * 2, edge)
                p.fillRect(cx - rr, cy - rr, rr * 2, rr * 2, paper)
                p.fillRect(cx + rr - px * 2, cy - rr, px * 2, rr * 2, shade)
                # winding line: the sheet's outer edge on the roll
                p.fillRect(cx - rr, cy + rr - px * 2, rr * 2, px, shade)
                # core hole
                ch = max(px * 2, rr // 2)
                p.fillRect(cx - ch // 1 + ch // 2 - ch // 2, cy - ch // 2,
                           ch, ch, core)
                p.fillRect(cx - ch // 4, cy - ch // 4, ch // 2, ch // 2, hole)
                # spinning tick so the roll visibly turns as you scroll
                ang = self.mgr.inputs.scroll_accum * 0.5 + now * 1.2
                mx = cx + int(math.cos(ang) * (rr - px * 1.5))
                my = cy + int(math.sin(ang) * (rr - px * 1.5))
                p.fillRect(mx - px // 2, my - px // 2, px, px, shade)
                p.setRenderHint(QPainter.Antialiasing, True)

        # thinking face: thought dots drifting above the head
        if self.state == THINK:
            p.setPen(Qt.NoPen)
            bx0 = r.center().x() + r.width() // 5
            for i in range(3):
                ph = (now * 1.6 + i * 0.45) % 1.4
                col = QColor("#8a93a3")
                col.setAlphaF(max(0.15, 1.0 - ph / 1.4))
                p.setBrush(col)
                rad = (i + 2) * s * 0.26
                p.drawEllipse(QPointF(bx0 + i * s * 1.2,
                                      r.top() - 6 - i * s * 0.9 - ph * 3),
                              rad, rad)

        p.setFont(QFont("Arial", max(9, s * 2)))
        for h in self.hearts:
            col = QColor("#e56a8a")
            col.setAlphaF(max(0.0, min(1.0, h["life"])))
            p.setPen(col)
            p.drawText(QPointF(h["x"], h["y"]), "♥")
        p.setFont(QFont("Arial", max(8, int(s * 1.6)), QFont.Bold))
        for z in self.zzz:
            col = QColor("#7d8aa5")
            col.setAlphaF(max(0.0, min(1.0, z["life"] / 2)))
            p.setPen(col)
            p.drawText(QPointF(z["x"], z["y"]), "z")
        for nt in self.notes:                      # floating music notes
            col = QColor("#b48ae0")
            col.setAlphaF(max(0.0, min(1.0, nt["life"])))
            p.setPen(col)
            p.drawText(QPointF(nt["x"], nt["y"]),
                       "♪" if int(nt["seed"] * 7) % 2 else "♫")
        p.setPen(Qt.NoPen)
        for st in self.steam:                      # rising steam puffs
            grow_p = 1.0 - max(0.0, min(1.0, st["life"]))
            col = QColor("#ef6a5a")
            col.setAlphaF(max(0.0, min(0.85, st["life"])))
            p.setBrush(col)
            rad = s * (0.45 + grow_p * 0.55)
            p.drawEllipse(QPointF(st["x"], st["y"]), rad, rad)

        # speech bubble (temporary) or pinned note (persistent)
        text, bg, fg = None, QColor(255, 253, 246, 252), QColor("#3a2f26")
        if now < self.bubble_until and self.bubble_text:
            text = self.bubble_text
            if self.bubble_color:
                bg = QColor(self.bubble_color)
                fg = QColor("#ffffff")
        elif self.index == 0 and self.gcfg.get("pinned"):
            text = "📌 " + self.gcfg["pinned"]
        if text:
            maxw = self.width() - 6           # the window is wider now
            fnt = QFont("Arial", 10)
            for pt in (10, 9, 8):             # wrap first; shrink only if huge
                fnt.setPointSize(pt)
                p.setFont(fnt)
                fm = p.fontMetrics()
                br = fm.boundingRect(QRect(0, 0, maxw - 20, 1000),
                                     Qt.TextWordWrap | Qt.AlignLeft, text)
                th = br.height() + 12
                if th <= TOP_MARGIN - 10:
                    break
            tw = min(maxw, br.width() + 20)
            th = min(th, TOP_MARGIN - 10)
            bx = max(2, min(self.width() - tw - 2, r.center().x() - tw // 2))
            by = 3
            path = QPainterPath()
            path.addRoundedRect(bx, by, tw, th, 10, 10)
            tailx = min(max(r.center().x(), bx + 12), bx + tw - 12)
            tail = QPainterPath()
            tail.moveTo(tailx - 6, by + th - 1)
            tail.lineTo(tailx + 6, by + th - 1)
            tail.lineTo(tailx + 1, by + th + 7)
            tail.lineTo(tailx - 1, by + th + 7)
            tail.closeSubpath()
            path = path.united(tail)
            # subtle shadow (limited headroom, so keep it light)
            for off, a in ((3, 22), (1, 30)):
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0, a))
                p.save(); p.translate(0, off); p.drawPath(path); p.restore()
            border = (QColor(70, 52, 40, 60) if not self.bubble_color
                      or now >= self.bubble_until
                      else QColor(255, 255, 255, 90))
            p.setPen(QPen(border, 1.5))
            p.setBrush(bg)
            p.drawPath(path)
            p.setPen(fg)
            p.drawText(QRect(int(bx + 8), int(by), int(tw - 16), int(th)),
                       Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap, text)

        # floating pixel Pomodoro timer next to the cat (primary only)
        if self.index == 0 and self.mgr.pomo_end is not None:
            remaining = max(0, int(self.mgr.pomo_end - now))
            mm, ss = divmod(remaining, 60)
            kind = self.mgr.pomo_kind
            chip = f"{'Focus' if kind == 'focus' else 'Break'} {mm:02d}:{ss:02d}"
            p.setFont(QFont("Consolas", 8, QFont.Bold))
            fm = p.fontMetrics()
            cw = fm.horizontalAdvance(chip) + 10
            chh = fm.height() + 4
            cx0, cy0 = 2, self.height() - chh - 2
            p.setPen(QColor("#1e3b1e") if kind != "focus" else QColor("#5c1512"))
            p.setBrush(QColor("#4caf50") if kind != "focus"
                       else QColor("#e05a4e"))
            p.drawRoundedRect(cx0, cy0, cw, chh, 3, 3)
            p.setPen(QColor("#ffffff"))
            p.drawText(QRect(cx0, cy0, cw, chh), Qt.AlignCenter, chip)
        p.end()


def main():
    args = sys.argv[1:]
    quiet = ("--autostart" in args or "--restart" in args or _just_booted())
    # a click on the shortcut while a cat runs: that cat opens Settings
    if not quiet and ask_running_cat_for_settings():
        sys.exit(0)
    claim_single_instance()      # any older cat stands down (and shuts up)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sondercat_gray.ico")
    if os.path.exists(ico):
        app.setWindowIcon(QIcon(ico))
    global CAT_ART
    CAT_ART = CatArt.load()      # None -> classic cat (and self-heal fetches it)
    mgr = Manager(app)
    if PLATFORM_NOTE == "wayland":
        mgr.say_primary("Pure Wayland session: some tricks are limited — "
                        "an X11/Xorg login gives me superpowers!", 8)
    else:
        mgr.say_primary("nyang! 🐾", 3)
    if not quiet:                 # opened by a click: show Settings too
        QTimer.singleShot(1200, mgr.open_settings)
    _flag_autostart_shortcut()
    sys.exit(app.exec())


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        _fatal("SondeR cat crashed while starting.",
               traceback.format_exc())
        sys.exit(1)
