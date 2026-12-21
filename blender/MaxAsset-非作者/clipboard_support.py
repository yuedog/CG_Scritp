# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Read copied file paths from the operating-system clipboard."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import unquote, urlparse
import json
import os
import re
import shutil
import subprocess
import sys
import time


CF_HDROP = 15
_QUOTED_VALUE = re.compile(r'"([^"]+)"')
_WINDOWS_FILE_URI_PATH = re.compile(r"^/[A-Za-z]:/")
_GNOME_CLIPBOARD_ACTIONS = frozenset({"copy", "cut"})
_CLIPBOARD_COMMAND_TIMEOUT = 1.0

_MACOS_PASTEBOARD_SCRIPT = r"""
ObjC.import('AppKit');
const pasteboard = $.NSPasteboard.generalPasteboard;
let values = ObjC.unwrap(
    pasteboard.propertyListForType('NSFilenamesPboardType'));
if (!Array.isArray(values)) {
    values = values ? [values] : [];
}
if (values.length === 0) {
    const fileURL = ObjC.unwrap(
        pasteboard.stringForType('public.file-url'));
    if (fileURL) {
        values = [fileURL];
    }
}
JSON.stringify(values);
"""


def _is_windows() -> bool:
    return sys.platform == "win32"


def _file_uri_to_path(value: str) -> str:
    parsed = urlparse(value)
    path = unquote(parsed.path)
    host = unquote(parsed.netloc or "")
    if host and host.casefold() != "localhost":
        if _is_windows():
            windows_path = path.replace("/", "\\")
            return rf"\\{host}{windows_path}"
        return f"//{host}{path}"
    if _is_windows() and _WINDOWS_FILE_URI_PATH.match(path):
        path = path[1:]
    return path.replace("/", "\\" if _is_windows() else "/")


def parse_clipboard_text(text: str | None) -> tuple[str, ...]:
    """Parse paths copied as text, including quoted paths and file URIs."""

    if not text:
        return ()

    normalized = str(text).replace("\x00", "\n").strip()
    if not normalized:
        return ()

    quoted = _QUOTED_VALUE.findall(normalized)
    candidates = quoted if quoted else normalized.splitlines()
    result = []
    for candidate in candidates:
        value = candidate.strip().strip('"').strip()
        if (
                not value
                or value.casefold() in _GNOME_CLIPBOARD_ACTIONS
                or value.startswith("#")):
            continue
        if value.casefold().startswith("file://"):
            value = _file_uri_to_path(value)
        result.append(value)
    return tuple(result)


def _run_clipboard_command(command: Iterable[str]) -> str:
    """Run one optional platform clipboard helper without opening a shell."""

    try:
        result = subprocess.run(
            tuple(command),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
            timeout=_CLIPBOARD_COMMAND_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


def read_windows_file_drop_paths() -> tuple[str, ...]:
    """Read Windows Explorer's CF_HDROP clipboard payload without pywin32."""

    if sys.platform != "win32":
        return ()

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    user32.IsClipboardFormatAvailable.argtypes = (wintypes.UINT,)
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.OpenClipboard.argtypes = (wintypes.HWND,)
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = ()
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = (wintypes.UINT,)
    user32.GetClipboardData.restype = wintypes.HANDLE
    shell32.DragQueryFileW.argtypes = (
        wintypes.HANDLE,
        wintypes.UINT,
        wintypes.LPWSTR,
        wintypes.UINT,
    )
    shell32.DragQueryFileW.restype = wintypes.UINT

    if not user32.IsClipboardFormatAvailable(CF_HDROP):
        return ()

    opened = False
    for _attempt in range(5):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.01)
    if not opened:
        return ()

    try:
        drop_handle = user32.GetClipboardData(CF_HDROP)
        if not drop_handle:
            return ()

        count = shell32.DragQueryFileW(
            drop_handle, 0xFFFFFFFF, None, 0)
        paths = []
        for index in range(count):
            length = shell32.DragQueryFileW(
                drop_handle, index, None, 0)
            if not length:
                continue
            buffer = ctypes.create_unicode_buffer(length + 1)
            copied = shell32.DragQueryFileW(
                drop_handle, index, buffer, length + 1)
            if copied:
                paths.append(buffer.value)
        return tuple(paths)
    finally:
        user32.CloseClipboard()


def read_macos_file_drop_paths() -> tuple[str, ...]:
    """Read file URLs copied by Finder from the macOS pasteboard."""

    executable = shutil.which("osascript")
    if not executable:
        return ()
    output = _run_clipboard_command((
        executable,
        "-l", "JavaScript",
        "-e", _MACOS_PASTEBOARD_SCRIPT,
    ))
    if not output:
        return ()
    try:
        payload = json.loads(output)
    except (TypeError, ValueError):
        return parse_clipboard_text(output)
    if isinstance(payload, str):
        payload = (payload,)
    if not isinstance(payload, (list, tuple)):
        return ()
    paths = []
    for item in payload:
        value = str(item or "").strip()
        if not value:
            continue
        if value.casefold().startswith("file://"):
            value = _file_uri_to_path(value)
        paths.append(value)
    return tuple(paths)


def read_linux_file_drop_paths() -> tuple[str, ...]:
    """Read copied-file URI lists from common Wayland and X11 helpers.

    Blender's own text clipboard remains the fallback when these optional
    desktop tools are unavailable.  Commands are never invoked through a
    shell and are bounded by a short timeout so a clipboard owner cannot
    block the Blender UI indefinitely.
    """

    commands = []
    wayland_display = os.environ.get("WAYLAND_DISPLAY")
    x11_display = os.environ.get("DISPLAY")
    wl_paste = shutil.which("wl-paste") if wayland_display else None
    if wl_paste:
        commands.extend((
            (wl_paste, "--no-newline", "--type",
             "x-special/gnome-copied-files"),
            (wl_paste, "--no-newline", "--type", "text/uri-list"),
            (wl_paste, "--no-newline"),
        ))
    xclip = shutil.which("xclip") if x11_display else None
    if xclip:
        commands.extend((
            (xclip, "-selection", "clipboard", "-t",
             "x-special/gnome-copied-files", "-o"),
            (xclip, "-selection", "clipboard", "-t",
             "text/uri-list", "-o"),
            (xclip, "-selection", "clipboard", "-o"),
        ))
    xsel = shutil.which("xsel") if x11_display else None
    if xsel:
        commands.append((xsel, "--clipboard", "--output"))

    for command in commands:
        paths = parse_clipboard_text(_run_clipboard_command(command))
        if paths:
            return paths
    return ()


def read_native_file_drop_paths() -> tuple[str, ...]:
    """Read the operating system's native copied-file payload."""

    if _is_windows():
        return read_windows_file_drop_paths()
    if sys.platform == "darwin":
        return read_macos_file_drop_paths()
    if sys.platform.startswith("linux"):
        return read_linux_file_drop_paths()
    return ()


def normalize_existing_paths(paths: Iterable[str | os.PathLike[str]]) -> tuple[Path, ...]:
    """Expand, resolve, deduplicate, and retain existing clipboard paths."""

    result = []
    seen = set()
    for value in paths:
        if value is None:
            continue
        expanded = os.path.expandvars(os.path.expanduser(os.fspath(value)))
        if not expanded:
            continue
        try:
            path = Path(expanded).resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            continue
        if not path.exists():
            continue
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return tuple(result)


def read_clipboard_paths(
        text_fallback: str | None = None,
        file_drop_reader: Callable[[], Iterable[str]] | None = None,
) -> tuple[Path, ...]:
    """Read copied files, preferring native file-drop data over clipboard text."""

    reader = file_drop_reader or read_native_file_drop_paths
    try:
        file_drop_paths = tuple(reader())
    except (OSError, RuntimeError, ValueError):
        file_drop_paths = ()

    candidates = (
        file_drop_paths
        if file_drop_paths
        else parse_clipboard_text(text_fallback)
    )
    return normalize_existing_paths(candidates)
