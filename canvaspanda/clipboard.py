"""Plain-text Windows clipboard access with ctypes, from MSMD.

Needed because a full-window app gets Ctrl+V and right-clicks itself, where the
terminal would otherwise paste.
"""

import ctypes
import time

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
_OPEN_TRIES = 10          # another program may have the clipboard open for a moment


def _api():
    from ctypes import wintypes as wt
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, args, res in [
        ("OpenClipboard", [wt.HWND], wt.BOOL),
        ("CloseClipboard", [], wt.BOOL),
        ("EmptyClipboard", [], wt.BOOL),
        ("GetClipboardData", [wt.UINT], wt.HANDLE),
        ("SetClipboardData", [wt.UINT, wt.HANDLE], wt.HANDLE),
        ("IsClipboardFormatAvailable", [wt.UINT], wt.BOOL),
        ("CountClipboardFormats", [], ctypes.c_int),
    ]:
        fn = getattr(user32, name)
        fn.argtypes, fn.restype = args, res
    for name, args, res in [
        ("GlobalAlloc", [wt.UINT, ctypes.c_size_t], wt.HGLOBAL),
        ("GlobalLock", [wt.HGLOBAL], ctypes.c_void_p),
        ("GlobalUnlock", [wt.HGLOBAL], wt.BOOL),
        ("GlobalFree", [wt.HGLOBAL], wt.HGLOBAL),
    ]:
        fn = getattr(kernel32, name)
        fn.argtypes, fn.restype = args, res
    return user32, kernel32


class _Open:
    """with _Open(user32): the clipboard is open inside the block."""

    def __init__(self, user32):
        self.user32 = user32

    def __enter__(self):
        for _ in range(_OPEN_TRIES):
            if self.user32.OpenClipboard(None):
                return self
            time.sleep(0.01)
        raise OSError("the clipboard is busy")

    def __exit__(self, *exc):
        self.user32.CloseClipboard()


def get_text():
    """The clipboard's text ("" if it's empty). Raises if it holds something
    that isn't text, so the caller leaves it alone."""
    user32, kernel32 = _api()
    with _Open(user32):
        if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                return ""
            try:
                return ctypes.wstring_at(pointer)
            finally:
                kernel32.GlobalUnlock(handle)
        if user32.CountClipboardFormats() == 0:
            return ""
    raise OSError("the clipboard holds something other than text")


def set_text(text):
    """Replace the clipboard's contents with `text`."""
    user32, kernel32 = _api()
    data = ctypes.create_unicode_buffer(text)   # UTF-16 with a closing 0
    size = ctypes.sizeof(data)
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
    if not handle:
        raise OSError("out of memory for the clipboard")
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        kernel32.GlobalFree(handle)
        raise OSError("couldn't lock clipboard memory")
    ctypes.memmove(pointer, data, size)
    kernel32.GlobalUnlock(handle)
    try:
        with _Open(user32):
            user32.EmptyClipboard()
            if not user32.SetClipboardData(CF_UNICODETEXT, handle):
                raise OSError("couldn't set the clipboard")
    except Exception:
        kernel32.GlobalFree(handle)   # still ours: Windows only owns it once set
        raise
