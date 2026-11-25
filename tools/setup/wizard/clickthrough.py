"""One bounded walk through the REAL wizard window, with a picture of every stop (docs/work-plans/installer-style.md section 8:
what a windowless render cannot show). It OPENS A WINDOW: on the user's PC ask first, every time.

  python tools/setup/wizard/clickthrough.py EXE OUT_DIR [--game FOLDER]

What it does, in about a minute: starts EXE with --game FOLDER (a stand-in game folder, so no real install is looked at beyond
what the locators read), takes a picture of page 1, of one hovered button, of keyboard focus after Tab and of the folder picker
(opened and cancelled; that picture shows the PC's drives, so it is deleted at the end), then walks the pages up to the Install
step with a picture of each, and leaves with Cancel. It never presses Install or a button that opens a web page. The Licences
window and the last page need an install first; they are drawn without a window by the tests.

How it stays out of the user's way: buttons are pressed with Space posted to the button itself, keys are posted to the control, pictures are taken with PrintWindow (the window's own content, whatever lies on top of it). The mouse pointer is moved
once, for the hover picture, and only when the button under that point really is the wizard's; it is put back at once.
If anything goes wrong the wizard's process is ended. Prints one JSON line with what happened.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import time

from PIL import Image

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
HWND, HDC, LPARAM, WPARAM = wt.HWND, wt.HDC, wt.LPARAM, wt.WPARAM
ENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, HWND, LPARAM)
user32.EnumWindows.argtypes = (ENUMPROC, LPARAM)
user32.EnumChildWindows.argtypes = (HWND, ENUMPROC, LPARAM)
user32.GetWindowThreadProcessId.argtypes = (HWND, ctypes.POINTER(wt.DWORD))
user32.IsWindowVisible.argtypes = (HWND,)
user32.GetWindowTextW.argtypes = (HWND, wt.LPWSTR, ctypes.c_int)
user32.GetClassNameW.argtypes = (HWND, wt.LPWSTR, ctypes.c_int)
user32.GetWindowRect.argtypes = (HWND, ctypes.POINTER(wt.RECT))
user32.GetWindowDC.argtypes = (HWND,)
user32.GetWindowDC.restype = HDC
user32.ReleaseDC.argtypes = (HWND, HDC)
user32.PrintWindow.argtypes = (HWND, HDC, wt.UINT)
user32.PostMessageW.argtypes = (HWND, wt.UINT, WPARAM, LPARAM)
user32.GetForegroundWindow.restype = HWND
user32.SetForegroundWindow.argtypes = (HWND,)
user32.WindowFromPoint.argtypes = (wt.POINT,)
user32.WindowFromPoint.restype = HWND
user32.GetCursorPos.argtypes = (ctypes.POINTER(wt.POINT),)
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.IsWindow.argtypes = (HWND,)
user32.IsWindowEnabled.argtypes = (HWND,)
user32.SendMessageTimeoutW.argtypes = (HWND, wt.UINT, WPARAM, LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t))
user32.SendMessageTimeoutW.restype = ctypes.c_size_t
gdi32.CreateCompatibleDC.argtypes = (HDC,)
gdi32.CreateCompatibleDC.restype = HDC
gdi32.CreateCompatibleBitmap.argtypes = (HDC, ctypes.c_int, ctypes.c_int)
gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
gdi32.SelectObject.argtypes = (HDC, wt.HGDIOBJ)
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = (wt.HGDIOBJ,)
gdi32.DeleteDC.argtypes = (HDC,)
gdi32.GetDIBits.argtypes = (HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT)

BM_CLICK, WM_CLOSE, WM_KEYDOWN, WM_KEYUP = 0x00F5, 0x0010, 0x0100, 0x0101
VK_TAB, VK_SPACE, VK_DOWN = 0x09, 0x20, 0x28
PW_RENDERFULLCONTENT = 2


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


def text_of(h):
    b = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(h, b, 256)
    return b.value


def class_of(h):
    b = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(h, b, 256)
    return b.value


def rect_of(h):
    r = wt.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def top_windows(pid):
    """Visible top-level windows of the process: [(hwnd, title, class)]."""
    out = []

    def cb(h, _):
        p = wt.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(h):
            out.append((h, text_of(h), class_of(h)))
        return True
    user32.EnumWindows(ENUMPROC(cb), 0)
    return out


def children(h):
    out = []

    def cb(c, _):
        out.append((c, text_of(c), class_of(c)))
        return True
    user32.EnumChildWindows(h, ENUMPROC(cb), 0)
    return out


def button(h, text):
    """The visible child button whose text starts with `text`; None when there is none."""
    for c, t, cls in children(h):
        if "BUTTON" in cls.upper() and t.startswith(text) and user32.IsWindowVisible(c):
            return c
    return None


def capture(h, path):
    """The window's own picture (PrintWindow), frame included, whatever covers it on the screen."""
    l, t, r, b = rect_of(h)
    w, hgt = r - l, b - t
    dc = user32.GetWindowDC(h)
    mem = gdi32.CreateCompatibleDC(dc)
    bmp = gdi32.CreateCompatibleBitmap(dc, w, hgt)
    old = gdi32.SelectObject(mem, bmp)
    ok = user32.PrintWindow(h, mem, PW_RENDERFULLCONTENT)
    gdi32.SelectObject(mem, old)
    bi = BITMAPINFOHEADER()
    bi.biSize, bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = ctypes.sizeof(bi), w, -hgt, 1, 32
    buf = ctypes.create_string_buffer(w * hgt * 4)
    gdi32.GetDIBits(mem, bmp, 0, hgt, buf, ctypes.byref(bi), 0)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(h, dc)
    Image.frombuffer("RGBA", (w, hgt), buf, "raw", "BGRA", 0, 1).convert("RGB").save(path)
    return bool(ok)


def settle(h, seconds=15.0):
    """Waits until the window's thread answers again (it has worked off what was posted to it and is not busy), and returns how long
    that took. A picture taken while the thread is busy shows the page from before."""
    t = time.time()
    res = ctypes.c_size_t()
    for _ in range(2):                                    # twice: the first answer can come before a posted click was taken up
        user32.SendMessageTimeoutW(h, 0, 0, 0, 0x0002, int(seconds * 1000), ctypes.byref(res))        # WM_NULL, SMTO_ABORTIFHUNG
        time.sleep(0.05)
    return round(time.time() - t, 2)


def press(h):
    """Presses a button the way the keyboard does: Space down and up, posted to the button. A WinForms button clicks on Space up whether
    or not its window is the active one; BM_CLICK is ignored by a button of a window that is not active (Windows' own rule)."""
    user32.PostMessageW(h, WM_KEYDOWN, VK_SPACE, 0x00390001)
    user32.PostMessageW(h, WM_KEYUP, VK_SPACE, 0xC0390001)


def grab(h):
    """The window's picture as bytes (for comparing)."""
    path = os.path.join(os.environ.get("TEMP", "."), "jc3_clickthrough_%d.png" % os.getpid())
    capture(h, path)
    with open(path, "rb") as f:
        data = f.read()
    os.remove(path)
    return data


def changed(h, before, seconds):
    """Waits until the window looks different from `before` and then stays the same for half a second (a page that runs a check
    redraws more than once). Returns the seconds it took, or None when nothing changed in time."""
    t0 = time.time()
    end = t0 + seconds
    last = before
    while time.time() < end:
        settle(h, 5)
        now = grab(h)
        if now != before:
            time.sleep(0.5)
            settle(h, 5)
            again = grab(h)
            if again == now:
                return round(time.time() - t0, 1)
            last = again
        time.sleep(0.2)
    return None if last == before else round(time.time() - t0, 1)


def wait_for(fn, seconds, step=0.1):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return None


def main(argv):
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)      # the same pixels as the wizard: its sizes are device pixels
    except (AttributeError, OSError):
        user32.SetProcessDPIAware()
    exe, out = os.path.abspath(argv[0]), os.path.abspath(argv[1])
    game = os.path.abspath(argv[argv.index("--game") + 1]) if "--game" in argv else None
    os.makedirs(out, exist_ok=True)
    log = {"steps": [], "problems": []}

    def shot(h, name):
        ok = capture(h, os.path.join(out, name + ".png"))
        log["steps"].append(name if ok else name + " (PrintWindow refused)")

    cursor = wt.POINT()
    user32.GetCursorPos(ctypes.byref(cursor))
    trace = os.path.join(out, "trace.log")              # the wizard's own timing marks (src/Trace.cs)
    if os.path.exists(trace):
        os.remove(trace)
    proc = subprocess.Popen([exe] + (["--game", game] if game else []), env=dict(os.environ, JC3_SETUP_TRACE=trace))
    t0 = time.time()
    try:
        def main_window():
            return next((h for h, t, _ in top_windows(proc.pid) if t.startswith("JC3 Map Editor setup")), None)
        w = wait_for(main_window, 20)
        if not w:
            log["problems"].append("no wizard window after 20 s (exit code %s)" % proc.poll())
            return 1
        time.sleep(1.2)                                       # the first page runs its checks when it is shown
        user32.SetForegroundWindow(w)
        time.sleep(0.3)
        log["foreground"] = user32.GetForegroundWindow() == w
        log["window"] = [r - l for l, r in ((rect_of(w)[0], rect_of(w)[2]), (rect_of(w)[1], rect_of(w)[3]))]
        shot(w, "real_1")

        # hover: the pointer goes to a harmless button for a moment, if that spot of the screen really is that button
        b = button(w, "Look in Steam again") or button(w, "Cancel")
        if b:
            l, t, r, bt = rect_of(b)
            pt = wt.POINT((l + r) // 2, (t + bt) // 2)
            if user32.WindowFromPoint(pt) == b:
                user32.SetCursorPos(pt.x, pt.y)
                time.sleep(0.35)
                shot(w, "real_1_hover")
                user32.SetCursorPos(cursor.x, cursor.y)
                time.sleep(0.2)
            else:
                log["problems"].append("hover not tried: another window covers the button")

        # keyboard focus: Tab, posted to the wizard's first button (the dialog-key handling of its message loop moves the focus)
        first = button(w, "Use another folder") or button(w, "Point to the Just Cause 3 folder") or b
        if first:
            user32.PostMessageW(first, WM_KEYDOWN, VK_TAB, 0)
            user32.PostMessageW(first, WM_KEYUP, VK_TAB, 0)
            time.sleep(0.4)
            shot(w, "real_1_tab")

        # the folder picker: opened, pictured, cancelled
        pick = button(w, "Use another folder") or button(w, "Point to the Just Cause 3 folder")
        if pick:
            press(pick)
            dlg = wait_for(lambda: next((h for h, _, cls in top_windows(proc.pid) if h != w and cls == "#32770"), None), 6)
            if dlg:
                time.sleep(1.0)
                shot(dlg, "real_folder_picker")
                user32.PostMessageW(dlg, WM_CLOSE, 0, 0)
                if not wait_for(lambda: not user32.IsWindow(dlg), 5):
                    log["problems"].append("the folder picker did not close")
                log["busy_after_picker_s"] = settle(w, 30)   # how long the wizard does not answer after the picker went away
            else:
                log["problems"].append("the folder picker did not open (exit code %s)" % proc.poll())
            time.sleep(0.4)

        # the pages, by their Next button, up to the Install step. Install itself is never pressed: on a payload without the
        # packages it would download them, and the install is tested without a window (tools/setup/test_wizard.py).
        for page in (2, 3, 4, 5, 6):
            nxt = button(w, "Next")
            if not nxt or not user32.IsWindowEnabled(nxt):
                log["problems"].append("page %d: Next cannot be pressed" % (page - 1))
                break
            before = grab(w)
            press(nxt)
            seconds = changed(w, before, 60)
            log.setdefault("page_seconds", {})[str(page)] = seconds
            if seconds is None:
                log["problems"].append("page %d: the window did not change within 60 s after Next" % page)
                break
            shot(w, "real_%d" % page)

        # leave: Cancel, pressed like a key, so it works whether or not the window is active
        end = button(w, "Cancel")
        if end:
            press(end)
        else:
            user32.PostMessageW(w, WM_CLOSE, 0, 0)
        try:
            log["exit_code"] = proc.wait(10)
        except subprocess.TimeoutExpired:
            log["problems"].append("the wizard did not close by itself")
        return 0
    finally:
        try:
            os.remove(os.path.join(out, "real_folder_picker.png"))     # it lists the PC's drives and network places: the log says it opened
        except OSError:
            pass
        if proc.poll() is None:
            proc.kill()
            log["killed"] = True
        now = wt.POINT()
        user32.GetCursorPos(ctypes.byref(now))
        log["seconds"] = round(time.time() - t0, 1)
        try:
            with open(trace, encoding="utf-8") as f:
                log["trace"] = [l.rstrip() for l in f]
        except OSError:
            pass
        print(json.dumps(log))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
