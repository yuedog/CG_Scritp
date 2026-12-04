# SPDX-License-Identifier: MIT

bl_info = {
    "name": "Explorer & File Manager Path Sync",
    "author": "Codex",
    "version": (1, 1, 0),
    "blender": (3, 6, 0),
    "location": "File Browser Header",
    "description": (
        "Sync Blender's file browser to the front-most Windows file manager "
        "folder (Explorer, Arke, OneCommander, Files, DOpus, Total Commander, etc.)."
    ),
    "category": "System",
}

import ctypes
from ctypes import wintypes
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import urllib.parse
import xml.etree.ElementTree as ET
import zlib

import bpy
import bpy.utils.previews
from bpy.props import BoolProperty, FloatProperty, StringProperty


_SYNCED_FILE_BROWSERS = set()
_HEADER_DRAW_REGISTERED = False
_DIRECTORY_PATH_DRAW_PATCHED = False
_ORIGINAL_DIRECTORY_PATH_DRAW = None
_PREVIEW_COLLECTION = None

_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E
_WM_COPYDATA = 0x004A
_WM_USER = 0x0400
_PM_REMOVE = 0x0001
_SMTO_ABORTIFHUNG = 0x0002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_HWND_MESSAGE = ctypes.c_void_p(-3)

_ARKE_COPYDATA_MAGIC = 0x454B5241  # "ARKE" in little-endian ASCII
_XYPLORER_COPYDATA_EXEC_SCRIPT = 4194305  # 0x00400001
_XYPLORER_COPYDATA_RESOLVE_VAR = 4194306  # 0x00400002
_TC_MSG_USER_50 = _WM_USER + 50  # 1074

_ROOTED_PATH_START_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|\\\\[^\\/:*?\"<>|\r\n]+[\\/][^\\/:*?\"<>|\r\n]+)"
)
_IGNORED_CLASS_NAMES = {
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "windows.ui.core.corewindow",
    "tooltips_class32",
    "#32768",
}

_COPYDATA_LOCK = threading.Lock()

_LRESULT = ctypes.c_ssize_t
_WPARAM = ctypes.c_size_t
_LPARAM = ctypes.c_ssize_t


class _COPYDATASTRUCT(ctypes.Structure):
    _fields_ = [
        ("dwData", ctypes.c_size_t),
        ("cbData", wintypes.DWORD),
        ("lpData", ctypes.c_void_p),
    ]


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


_WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wintypes.HWND, wintypes.UINT, _WPARAM, _LPARAM)
_ENUM_WINDOWS_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, _LPARAM)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HANDLE),
    ]


_WIN32_CACHE = None


class _Win32Bindings:
    """Isolated Win32 ctypes bindings so global ctypes.windll signatures stay untouched."""

    def __init__(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.EnumWindows.argtypes = [_ENUM_WINDOWS_PROC, _LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL

        user32.EnumChildWindows.argtypes = [wintypes.HWND, _ENUM_WINDOWS_PROC, _LPARAM]
        user32.EnumChildWindows.restype = wintypes.BOOL

        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL

        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL

        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL

        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int

        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int

        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO)]
        user32.GetGUIThreadInfo.restype = wintypes.BOOL

        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND

        user32.FindWindowExW.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
        ]
        user32.FindWindowExW.restype = wintypes.HWND

        user32.SendMessageTimeoutW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            _WPARAM,
            _LPARAM,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        user32.SendMessageTimeoutW.restype = _LRESULT

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, _WPARAM, _LPARAM]
        user32.DefWindowProcW.restype = _LRESULT

        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM

        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL

        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND

        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL

        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.PeekMessageW.restype = wintypes.BOOL

        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL

        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = _LRESULT

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE

        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        self.user32 = user32
        self.kernel32 = kernel32


def _win32():
    global _WIN32_CACHE
    if not _is_windows():
        return None
    if _WIN32_CACHE is None:
        _WIN32_CACHE = _Win32Bindings()
    return _WIN32_CACHE


_EXPLORER_WINDOWS_SCRIPT = r"""
param(
    [string]$TabMapJson = "{}"
)

$ErrorActionPreference = "SilentlyContinue"
try {
    $utf8 = [System.Text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding = $utf8
    $OutputEncoding = $utf8
} catch {}

$tabMap = @{}
try {
    $parsed = $TabMapJson | ConvertFrom-Json
    if ($parsed) {
        foreach ($prop in $parsed.PSObject.Properties) {
            $tabMap[[string]$prop.Name] = [int64]$prop.Value
        }
    }
} catch {}

$needTabLookup = $false
foreach ($val in $tabMap.Values) {
    if ($val -ne 0) {
        $needTabLookup = $true
        break
    }
}

$hasShellHelper = $false
if ($needTabLookup) {
    try {
        $code = @'
using System;
using System.Runtime.InteropServices;

public static class ExplorerShellBrowserHelper {
    [ComImport, Guid("6D5140C1-7436-11CE-8034-00AA006009FA"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IServiceProvider {
        [PreserveSig]
        int QueryService(ref Guid guidService, ref Guid riid, out IntPtr ppvObject);
    }

    [ComImport, Guid("000214E2-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellBrowser {
        [PreserveSig]
        int GetWindow(out IntPtr phwnd);
    }

    public static long GetTabHwnd(object shellWindow) {
        try {
            var sp = shellWindow as IServiceProvider;
            if (sp == null) return 0;
            var sid = new Guid("4C96BE40-915C-11CF-99D3-00AA004AE837");
            var iid = new Guid("000214E2-0000-0000-C000-000000000046");
            IntPtr ptr = IntPtr.Zero;
            int hr = sp.QueryService(ref sid, ref iid, out ptr);
            if (hr != 0 || ptr == IntPtr.Zero) return 0;
            try {
                var sb = (IShellBrowser)Marshal.GetObjectForIUnknown(ptr);
                IntPtr tabHwnd = IntPtr.Zero;
                if (sb.GetWindow(out tabHwnd) == 0) {
                    return tabHwnd.ToInt64();
                }
            } finally {
                Marshal.Release(ptr);
            }
        } catch {}
        return 0;
    }
}
'@
        Add-Type -TypeDefinition $code -Language CSharp
        $hasShellHelper = $true
    } catch {}
}

$result = @()
$shell = New-Object -ComObject Shell.Application
foreach ($window in @($shell.Windows())) {
    try {
        $fullName = [string]$window.FullName
        if (-not $fullName) { continue }
        if ([System.IO.Path]::GetFileName($fullName).ToLowerInvariant() -ne "explorer.exe") { continue }

        $hwnd = [int64]$window.HWND
        if (-not $hwnd) { continue }

        $tabHwnd = [int64]0
        if ($hasShellHelper -and $tabMap.ContainsKey([string]$hwnd) -and $tabMap[[string]$hwnd] -ne 0) {
            $tabHwnd = [ExplorerShellBrowserHelper]::GetTabHwnd($window)
        }

        $path = $null
        $url = [string]$window.LocationURL
        if ($url -and $url.StartsWith("file:", [System.StringComparison]::OrdinalIgnoreCase)) {
            $uri = [System.Uri]$url
            $candidate = $uri.LocalPath
            if ([System.IO.Directory]::Exists($candidate)) {
                $path = $candidate
            }
        }

        if (-not $path) {
            try {
                $candidate = [string]$window.Document.Folder.Self.Path
                if ($candidate -and [System.IO.Directory]::Exists($candidate)) {
                    $path = $candidate
                }
            } catch {}
        }

        if ($path) {
            $result += [pscustomobject]@{
                hwnd = $hwnd
                tab_hwnd = $tabHwnd
                path = $path
            }
        }
    } catch {}
}

if ($result.Count -eq 0) {
    "[]"
} else {
    $result | ConvertTo-Json -Compress
}
"""


_UIA_PATH_SCRIPT = r"""
param(
    [string]$TargetsJson = "[]"
)

$ErrorActionPreference = "SilentlyContinue"
try {
    $utf8 = [System.Text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding = $utf8
    $OutputEncoding = $utf8
} catch {}

Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes

$targets = @()
try {
    $parsed = $TargetsJson | ConvertFrom-Json
    if ($parsed -is [System.Array]) {
        $targets = $parsed
    } elseif ($parsed) {
        $targets = @($parsed)
    }
} catch {}

function Get-ElementTextValue($el) {
    if (-not $el) { return $null }
    try {
        $vp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
            $v = [string]$vp.Current.Value
            if ($v -and $v.Trim()) { return $v.Trim() }
        }
    } catch {}
    try {
        $tp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$tp)) {
            $v = [string]$tp.DocumentRange.GetText(-1)
            if ($v -and $v.Trim()) { return $v.Trim() }
        }
    } catch {}
    try {
        $name = [string]$el.Current.Name
        if ($name -and $name.Trim()) { return $name.Trim() }
    } catch {}
    return $null
}

function Find-ByAutomationId($rootEl, [string]$id) {
    if (-not $rootEl) { return $null }
    try {
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::AutomationIdProperty,
            $id
        )
        return $rootEl.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
    } catch {
        return $null
    }
}

function Collect-ChromeCandidates($rootEl, [int]$maxNodes = 260) {
    $results = New-Object System.Collections.Generic.List[string]
    if (-not $rootEl) { return $results }

    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $queue = New-Object System.Collections.Generic.Queue[object]
    $queue.Enqueue(@($rootEl, 0))
    $visited = 0

    while ($queue.Count -gt 0 -and $visited -lt $maxNodes) {
        $pair = $queue.Dequeue()
        $node = $pair[0]
        $depth = $pair[1]
        $visited++

        $ct = $null
        $aid = ""
        $name = ""
        try {
            $ct = $node.Current.ControlType
            $aid = [string]$node.Current.AutomationId
            $name = [string]$node.Current.Name
        } catch {
            continue
        }

        if ($aid -eq "CurrentPathGet") {
            $val = Get-ElementTextValue $node
            if ($val) {
                $results.Clear()
                $results.Add($val)
                return $results
            }
        }

        if (
            $ct -eq [System.Windows.Automation.ControlType]::Edit -or
            $ct -eq [System.Windows.Automation.ControlType]::ComboBox -or
            $aid -match "(?i)address|path|location|omni|breadcrumb" -or
            $name -match "(?i)address|path|location|地址|路径"
        ) {
            $val = Get-ElementTextValue $node
            if ($val) { $results.Add($val) }
        }

        # Skip deep data containers (file lists, trees, grids) so large directories stay fast.
        if (
            $depth -ge 8 -or
            $ct -eq [System.Windows.Automation.ControlType]::List -or
            $ct -eq [System.Windows.Automation.ControlType]::DataGrid -or
            $ct -eq [System.Windows.Automation.ControlType]::Tree -or
            $ct -eq [System.Windows.Automation.ControlType]::Table -or
            $ct -eq [System.Windows.Automation.ControlType]::Menu -or
            $ct -eq [System.Windows.Automation.ControlType]::ToolTip
        ) {
            continue
        }

        try {
            $child = $walker.GetFirstChild($node)
            $siblingCount = 0
            while ($child -ne $null -and $siblingCount -lt 48) {
                $queue.Enqueue(@($child, $depth + 1))
                $child = $walker.GetNextSibling($child)
                $siblingCount++
            }
        } catch {}
    }

    return $results
}

$output = @()
$foundAuthoritative = $false
foreach ($hwndVal in $targets) {
    if ($foundAuthoritative) { break }
    $hwnd = [int64]$hwndVal
    if (-not $hwnd) { continue }

    $candidates = New-Object System.Collections.Generic.List[string]
    try {
        $el = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwnd)
        if ($el) {
            $currentPathEl = Find-ByAutomationId $el "CurrentPathGet"
            if ($currentPathEl) {
                $val = Get-ElementTextValue $currentPathEl
                if ($val) {
                    $candidates.Add($val)
                    $foundAuthoritative = $true
                }
            }

            if (-not $foundAuthoritative) {
                foreach ($knownId in @("AddressBar", "PathBox", "PART_EditableTextBox")) {
                    $hit = Find-ByAutomationId $el $knownId
                    if ($hit) {
                        $val = Get-ElementTextValue $hit
                        if ($val) { $candidates.Add($val) }
                    }
                }
            }

            if ($candidates.Count -eq 0) {
                foreach ($item in (Collect-ChromeCandidates $el 260)) {
                    $candidates.Add($item)
                }
            }
        }
    } catch {}

    if ($candidates.Count -gt 0) {
        $output += [pscustomobject]@{
            hwnd = $hwnd
            candidates = @($candidates)
        }
    }
}

if ($output.Count -eq 0) {
    "[]"
} else {
    $output | ConvertTo-Json -Compress -Depth 4
}
"""


def _is_windows():
    return platform.system().lower() == "windows"


def _addon_preferences():
    addon = bpy.context.preferences.addons.get(__name__)
    return addon.preferences if addon else None


def _powershell_executable():
    for executable in ("powershell.exe", "pwsh.exe"):
        found = shutil.which(executable)
        if found:
            return found

    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    fallback = os.path.join(
        system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    if os.path.isfile(fallback):
        return fallback
    return None


def _run_hidden_subprocess(args, timeout, stdin_text=None):
    startupinfo = None
    creationflags = 0
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        return subprocess.run(
            args,
            input=stdin_text,
            check=False,
            capture_output=True,
            creationflags=creationflags,
            encoding="utf-8",
            errors="replace",
            startupinfo=startupinfo,
            timeout=max(0.5, float(timeout)),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _run_powershell_json(script_text, script_args, timeout):
    executable = _powershell_executable()
    if not executable:
        return None

    script_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8-sig",
            suffix=".ps1",
            delete=False,
        ) as script_file:
            script_file.write(script_text)
            script_path = script_file.name

        cmd = [
            executable,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            script_path,
            *script_args,
        ]
        completed = _run_hidden_subprocess(cmd, timeout=timeout)
        if completed is None:
            return None

        output = (completed.stdout or "").strip().lstrip("\ufeff")
        if not output:
            return None

        return json.loads(output)
    except (OSError, json.JSONDecodeError):
        return None
    finally:
        if script_path and os.path.isfile(script_path):
            try:
                os.remove(script_path)
            except OSError:
                pass


def _is_rooted_windows_path(path):
    if not path:
        return False
    return bool(_ROOTED_PATH_START_RE.match(path))


def _normalize_directory(raw_path):
    if not raw_path or not isinstance(raw_path, str):
        return None

    candidate = raw_path.replace("\x00", "").strip()
    if not candidate:
        return None

    if candidate.startswith(("file://", "FILE://")):
        parsed = urllib.parse.urlparse(candidate)
        if parsed.scheme.lower() == "file":
            unquoted = urllib.parse.unquote(parsed.path or "")
            if parsed.netloc and parsed.netloc.lower() != "localhost":
                candidate = f"\\\\{parsed.netloc}{unquoted.replace('/', '\\')}"
            else:
                if len(unquoted) >= 3 and unquoted[0] == "/" and unquoted[2] == ":":
                    unquoted = unquoted[1:]
                candidate = unquoted.replace("/", "\\")

    if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in ('"', "'"):
        candidate = candidate[1:-1].strip()

    if not _is_rooted_windows_path(candidate):
        return None

    try:
        normalized = os.path.normpath(candidate)
    except (TypeError, ValueError):
        return None

    if len(normalized) == 2 and normalized[1] == ":":
        normalized += "\\"

    if not _is_rooted_windows_path(normalized):
        return None

    try:
        if os.path.isdir(normalized):
            return normalized
    except OSError:
        return None
    return None


def _clean_total_commander_path(raw_text):
    if not raw_text or not isinstance(raw_text, str):
        return None

    text = raw_text.replace("\x00", "").strip()
    if not text:
        return None

    if text.endswith(">"):
        text = text[:-1].strip()

    for suffix in (r"\*.*", r"/*.*", r"\*", r"/*"):
        if text.endswith(suffix):
            prefix = text[: -len(suffix)]
            if len(prefix) == 2 and prefix[1] == ":":
                prefix += "\\"
            text = prefix or text
            break

    direct = _normalize_directory(text)
    if direct:
        return direct

    # Total Commander may display a filter mask like C:\Folder\*.png
    tail = os.path.basename(text)
    if any(ch in tail for ch in ("*", "?")):
        parent = os.path.dirname(text)
        return _normalize_directory(parent)
    return None


def _extract_directory_from_text(text, cleaner=None):
    if not text or not isinstance(text, str):
        return None

    clean_fn = cleaner or _normalize_directory
    direct = clean_fn(text)
    if direct:
        return direct

    for match in _ROOTED_PATH_START_RE.finditer(text):
        tail = text[match.start() :]
        candidates = []

        stripped = tail.strip()
        if stripped:
            candidates.append(stripped)

        # Strip common trailing wrappers first while keeping inner spaces/hyphens intact.
        unwrapped = stripped.rstrip(" \t\r\n\"'])}>,;|")
        if unwrapped and unwrapped not in candidates:
            candidates.append(unwrapped)

        # Progressively trim trailing " - Title" / " | Title" / "]" segments from right to left
        # so folder names literally containing " - " or "(v2)" still match when they exist on disk.
        for delimiter in (" - ", " — ", " | ", "]", ")", "\t", "\r", "\n"):
            cur = stripped
            while delimiter in cur:
                idx = cur.rfind(delimiter)
                if idx <= 0:
                    break
                raw_part = cur[:idx].strip()
                if raw_part and raw_part not in candidates:
                    candidates.append(raw_part)
                trimmed_part = raw_part.rstrip(" \t\r\n\"'])}>")
                if trimmed_part and trimmed_part not in candidates:
                    candidates.append(trimmed_part)
                cur = cur[:idx]

        for candidate in candidates:
            valid = clean_fn(candidate)
            if valid:
                return valid
    return None


def _parse_hwnd(value):
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        try:
            return int(text, 0)
        except ValueError:
            return 0
    return 0


def _get_class_name(w32, hwnd):
    buf = ctypes.create_unicode_buffer(256)
    length = w32.user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value[:length] if length > 0 else ""


def _get_window_title(w32, hwnd):
    length = w32.user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    copied = w32.user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value[:copied] if copied > 0 else ""


def _get_window_text_cross_process(w32, hwnd, timeout_ms=300):
    length_res = ctypes.c_size_t(0)
    ok = w32.user32.SendMessageTimeoutW(
        hwnd,
        _WM_GETTEXTLENGTH,
        0,
        0,
        _SMTO_ABORTIFHUNG,
        timeout_ms,
        ctypes.byref(length_res),
    )
    if not ok:
        return _get_window_title(w32, hwnd)

    length = int(length_res.value)
    if length <= 0 or length > 32768:
        return ""

    buf = ctypes.create_unicode_buffer(length + 1)
    copied_res = ctypes.c_size_t(0)
    ok = w32.user32.SendMessageTimeoutW(
        hwnd,
        _WM_GETTEXT,
        length + 1,
        ctypes.addressof(buf),
        _SMTO_ABORTIFHUNG,
        timeout_ms,
        ctypes.byref(copied_res),
    )
    if not ok:
        return ""
    return buf.value


def _get_process_image_path(w32, pid, pid_cache):
    if not pid:
        return ""
    if pid in pid_cache:
        return pid_cache[pid]

    path = ""
    handle = w32.kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if handle:
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if w32.kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                path = buf.value[: size.value]
        finally:
            w32.kernel32.CloseHandle(handle)

    pid_cache[pid] = path
    return path


def _enumerate_child_windows(w32, parent_hwnd):
    children = []

    def callback(child_hwnd, _lparam):
        children.append(int(child_hwnd))
        return True

    w32.user32.EnumChildWindows(parent_hwnd, _ENUM_WINDOWS_PROC(callback), 0)
    return children


def _resolve_hosted_uwp_process(w32, hwnd, host_pid, pid_cache):
    """For ApplicationFrameWindow, resolve the actual CoreWindow child process executable."""
    fallback_exe = ""
    for child_hwnd in _enumerate_child_windows(w32, hwnd):
        child_pid_val = wintypes.DWORD(0)
        w32.user32.GetWindowThreadProcessId(child_hwnd, ctypes.byref(child_pid_val))
        child_pid = int(child_pid_val.value)
        if not child_pid or child_pid == host_pid:
            continue

        child_class = _get_class_name(w32, child_hwnd)
        exe_path = _get_process_image_path(w32, child_pid, pid_cache)
        if not exe_path:
            continue

        if child_class == "Windows.UI.Core.CoreWindow":
            return exe_path
        if not fallback_exe:
            fallback_exe = exe_path
    return fallback_exe


def _enumerate_top_windows():
    w32 = _win32()
    if w32 is None:
        return [], []

    pid_cache = {}
    foreground = []
    minimized = []

    def callback(hwnd, _lparam):
        if not w32.user32.IsWindowVisible(hwnd):
            return True

        hwnd_int = int(hwnd)
        is_iconic = bool(w32.user32.IsIconic(hwnd))
        if not is_iconic:
            rect = wintypes.RECT()
            if w32.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                if rect.right <= rect.left or rect.bottom <= rect.top:
                    return True

        class_name = _get_class_name(w32, hwnd_int)
        if class_name.lower() in _IGNORED_CLASS_NAMES:
            return True

        pid_val = wintypes.DWORD(0)
        tid = int(w32.user32.GetWindowThreadProcessId(hwnd_int, ctypes.byref(pid_val)))
        pid = int(pid_val.value)
        exe_path = _get_process_image_path(w32, pid, pid_cache)
        exe_name = os.path.basename(exe_path).lower() if exe_path else ""

        if exe_name == "applicationframehost.exe" and class_name == "ApplicationFrameWindow":
            hosted_exe = _resolve_hosted_uwp_process(w32, hwnd_int, pid, pid_cache)
            if hosted_exe:
                exe_path = hosted_exe
                exe_name = os.path.basename(hosted_exe).lower()

        info = {
            "hwnd": hwnd_int,
            "pid": pid,
            "tid": tid,
            "class_name": class_name,
            "title": _get_window_title(w32, hwnd_int),
            "exe_path": exe_path,
            "exe_name": exe_name,
            "is_iconic": is_iconic,
        }
        if is_iconic:
            minimized.append(info)
        else:
            foreground.append(info)
        return True

    w32.user32.EnumWindows(_ENUM_WINDOWS_PROC(callback), 0)
    return foreground, minimized


def _parse_custom_processes(preferences):
    raw = getattr(preferences, "custom_process_names", "") or ""
    names = set()
    for token in re.split(r"[,;\r\n]+", raw):
        item = token.strip().lower()
        if not item:
            continue
        if not item.endswith(".exe"):
            item += ".exe"
        names.add(item)
    return names


_GENERIC_FILE_MANAGER_LABELS = {
    "salamand.exe": "Altap Salamander",
    "uncom.exe": "Unreal Commander",
    "uncom64.exe": "Unreal Commander",
    "rx-explorer.exe": "RX-Explorer",
    "fpilot.exe": "File Pilot",
}


def _classify_window(win_info, preferences, custom_processes):
    class_name = win_info["class_name"]
    class_lower = class_name.lower()
    exe_name = win_info["exe_name"]

    if class_name in ("CabinetWClass", "ExploreWClass") and exe_name in ("", "explorer.exe"):
        return ("explorer", "Windows 资源管理器")

    if not getattr(preferences, "enable_third_party_managers", True):
        return None

    if class_name == "ArkeWindow" or (
        exe_name == "arke.exe"
        and not class_lower.startswith("arkewindow.")
        and "popup" not in class_lower
        and "tooltip" not in class_lower
    ):
        return ("arke", "Arke")

    if (
        exe_name in ("onecommander.exe", "onecommanderv3.exe", "onecommanderv2.exe")
        or exe_name.startswith("onecommander")
        or class_name.startswith("HwndWrapper[OneCommander")
    ):
        return ("onecommander", "OneCommander")

    if exe_name in ("files.exe", "files.app.exe"):
        return ("files_app", "Files")

    if class_name == "dopus.lister" or (
        exe_name == "dopus.exe"
        and class_name != "#32770"
        and "popup" not in class_lower
        and "progress" not in class_lower
    ):
        return ("dopus", "Directory Opus")

    if exe_name in ("totalcmd64.exe", "totalcmd.exe", "totalcmd64x.exe") or (
        class_name == "TTOTAL_CMD" and exe_name != "doublecmd.exe"
    ):
        return ("totalcmd", "Total Commander")

    if exe_name == "xyplorer.exe" or (
        class_name == "ThunderRT6FormDC" and "xyplorer" in exe_name
    ):
        return ("xyplorer", "XYplorer")

    if (
        exe_name in ("freecommander.exe", "freecommanderxe.exe")
        or class_name.startswith("TFreeCommander")
        or class_name == "FreeCommanderWindowClass"
    ):
        return ("freecommander", "FreeCommander")

    if exe_name == "doublecmd.exe":
        return ("doublecmd", "Double Commander")

    if exe_name.startswith("q-dir") or class_name.startswith("Q-Dir"):
        return ("qdir", "Q-Dir")

    if exe_name == "explorer++.exe" or class_name == "Explorer++":
        return ("explorerpp", "Explorer++")

    if exe_name == "multicommander.exe" or class_name.startswith("MultiCommander"):
        return ("multicommander", "Multi Commander")

    if exe_name in ("te64.exe", "te32.exe", "tablacus.exe"):
        return ("tablacus", "Tablacus Explorer")

    if exe_name == "clover.exe" or class_name.startswith("Clover_WidgetWin"):
        return ("clover", "Clover")

    if exe_name in _GENERIC_FILE_MANAGER_LABELS and class_name != "#32770":
        return ("generic", _GENERIC_FILE_MANAGER_LABELS[exe_name])

    if exe_name and exe_name in custom_processes and class_name != "#32770":
        label = os.path.splitext(os.path.basename(win_info["exe_path"]))[0] or exe_name
        return ("generic", label)

    return None


def _send_copydata_and_wait_reply(target_hwnd, dw_data, payload_builder, timeout_ms=1000):
    """Send WM_COPYDATA from a temporary message-only window and capture a synchronous reply."""
    w32 = _win32()
    if w32 is None or not target_hwnd:
        return None

    with _COPYDATA_LOCK:
        reply_data = []

        @ _WNDPROC
        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == _WM_COPYDATA and lparam:
                cds = ctypes.cast(lparam, ctypes.POINTER(_COPYDATASTRUCT)).contents
                if cds.cbData > 0 and cds.lpData:
                    reply_data.append(
                        (int(cds.dwData), ctypes.string_at(cds.lpData, cds.cbData))
                    )
                return 1
            return w32.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        hinst = w32.kernel32.GetModuleHandleW(None)
        class_name = f"BlenderFileBrowserSyncMsg_{os.getpid()}_{threading.get_ident()}"

        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wnd_proc
        wc.hInstance = hinst
        wc.lpszClassName = class_name

        atom = w32.user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            return None

        msg_hwnd = None
        try:
            msg_hwnd = w32.user32.CreateWindowExW(
                0,
                class_name,
                "",
                0,
                0,
                0,
                0,
                0,
                _HWND_MESSAGE,
                None,
                hinst,
                None,
            )
            if not msg_hwnd:
                return None

            msg_hwnd_int = int(msg_hwnd)
            payload_bytes = (
                payload_builder(msg_hwnd_int)
                if callable(payload_builder)
                else payload_builder
            )
            buf = ctypes.create_string_buffer(payload_bytes)
            cds = _COPYDATASTRUCT()
            cds.dwData = dw_data
            cds.cbData = len(payload_bytes)
            cds.lpData = ctypes.cast(buf, ctypes.c_void_p)

            result = ctypes.c_size_t(0)
            ok = w32.user32.SendMessageTimeoutW(
                target_hwnd,
                _WM_COPYDATA,
                msg_hwnd_int,
                ctypes.addressof(cds),
                _SMTO_ABORTIFHUNG,
                max(100, int(timeout_ms)),
                ctypes.byref(result),
            )
            if not ok:
                return None

            if not reply_data:
                msg = wintypes.MSG()
                while w32.user32.PeekMessageW(
                    ctypes.byref(msg), msg_hwnd, _WM_COPYDATA, _WM_COPYDATA, _PM_REMOVE
                ):
                    w32.user32.TranslateMessage(ctypes.byref(msg))
                    w32.user32.DispatchMessageW(ctypes.byref(msg))

            return reply_data[-1] if reply_data else None
        finally:
            if msg_hwnd:
                w32.user32.DestroyWindow(msg_hwnd)
            w32.user32.UnregisterClassW(class_name, hinst)


def _extract_path_from_arke_state(payload, target_hwnd=0):
    if not isinstance(payload, dict):
        return None

    windows = payload.get("windows")
    if not isinstance(windows, list):
        for key in ("data", "result", "state"):
            nested = payload.get(key)
            if isinstance(nested, dict) and isinstance(nested.get("windows"), list):
                windows = nested.get("windows")
                break
    if not isinstance(windows, list) or not windows:
        return None

    selected_win = None
    if target_hwnd:
        for win in windows:
            if isinstance(win, dict) and _parse_hwnd(win.get("hwnd")) == target_hwnd:
                selected_win = win
                break
    if selected_win is None:
        for win in windows:
            if isinstance(win, dict) and (win.get("active") is True or win.get("is_active") is True):
                selected_win = win
                break
    if selected_win is None:
        selected_win = next((win for win in windows if isinstance(win, dict)), None)
    if selected_win is None:
        return None

    def extract_from_pane(pane):
        if not isinstance(pane, dict):
            return None
        for key in ("path", "cwd", "directory"):
            path = _normalize_directory(pane.get(key))
            if path:
                return path
        return None

    def extract_from_tab(tab):
        if not isinstance(tab, dict):
            return None
        panes = tab.get("panes")
        if isinstance(panes, list) and panes:
            active_pane = next(
                (
                    p
                    for p in panes
                    if isinstance(p, dict) and (p.get("active") is True or p.get("is_active") is True)
                ),
                None,
            )
            if active_pane:
                found = extract_from_pane(active_pane)
                if found:
                    return found
            for pane in panes:
                found = extract_from_pane(pane)
                if found:
                    return found
        elif isinstance(panes, dict):
            active_key = tab.get("active_pane")
            if isinstance(active_key, str) and active_key in panes:
                found = extract_from_pane(panes.get(active_key))
                if found:
                    return found
            for pane in panes.values():
                if isinstance(pane, dict) and (
                    pane.get("active") is True or pane.get("is_active") is True
                ):
                    found = extract_from_pane(pane)
                    if found:
                        return found
            for pane in panes.values():
                found = extract_from_pane(pane)
                if found:
                    return found

        active_pane_obj = tab.get("active_pane")
        if isinstance(active_pane_obj, dict):
            found = extract_from_pane(active_pane_obj)
            if found:
                return found
        return extract_from_pane(tab)

    tabs = selected_win.get("tabs")
    if isinstance(tabs, list) and tabs:
        active_tab = next(
            (
                t
                for t in tabs
                if isinstance(t, dict) and (t.get("active") is True or t.get("is_active") is True)
            ),
            None,
        )
        if active_tab:
            found = extract_from_tab(active_tab)
            if found:
                return found
        for tab in tabs:
            found = extract_from_tab(tab)
            if found:
                return found

    return extract_from_pane(selected_win)


def _query_arke_path(win_info, preferences):
    hwnd = win_info["hwnd"]
    request_json = '{"v":1,"cmd":"state"}'

    reply = _send_copydata_and_wait_reply(
        hwnd,
        _ARKE_COPYDATA_MAGIC,
        request_json.encode("utf-8"),
        timeout_ms=min(1500, int(max(0.5, preferences.powershell_timeout) * 1000)),
    )
    if reply:
        _dw_data, raw_bytes = reply
        try:
            text = raw_bytes.decode("utf-8", errors="replace").rstrip("\x00").strip()
            if text:
                data = json.loads(text)
                path = _extract_path_from_arke_state(data, target_hwnd=hwnd)
                if path:
                    return path
        except json.JSONDecodeError:
            pass

    exe_path = win_info.get("exe_path", "")
    if exe_path and os.path.isfile(exe_path):
        for cmd_args, stdin_text in (
            ([exe_path, "--api", request_json], None),
            ([exe_path, "--api", "-"], request_json),
        ):
            completed = _run_hidden_subprocess(
                cmd_args,
                timeout=preferences.powershell_timeout,
                stdin_text=stdin_text,
            )
            if completed and completed.stdout:
                output = completed.stdout.strip().lstrip("\ufeff")
                if output:
                    try:
                        data = json.loads(output)
                        path = _extract_path_from_arke_state(data, target_hwnd=hwnd)
                        if path:
                            return path
                    except json.JSONDecodeError:
                        pass
                break

    return _query_generic_fallbacks(win_info, preferences)


def _query_totalcmd_path(win_info, preferences):
    w32 = _win32()
    if w32 is None:
        return None

    hwnd = win_info["hwnd"]
    active_res = ctypes.c_size_t(0)
    ok = w32.user32.SendMessageTimeoutW(
        hwnd,
        _TC_MSG_USER_50,
        1000,
        0,
        _SMTO_ABORTIFHUNG,
        300,
        ctypes.byref(active_res),
    )
    active_panel = int(active_res.value) if ok else 0

    if active_panel == 1:
        param_order = (9, 21, 10)
    elif active_panel == 2:
        param_order = (10, 21, 9)
    else:
        param_order = (21, 9, 10)

    for wparam in param_order:
        ctrl_res = ctypes.c_size_t(0)
        ok = w32.user32.SendMessageTimeoutW(
            hwnd,
            _TC_MSG_USER_50,
            wparam,
            0,
            _SMTO_ABORTIFHUNG,
            300,
            ctypes.byref(ctrl_res),
        )
        ctrl_hwnd = int(ctrl_res.value) if ok else 0
        if not ctrl_hwnd:
            continue

        text = _get_window_text_cross_process(w32, ctrl_hwnd)
        path = _clean_total_commander_path(text)
        if path:
            return path

    return _query_generic_fallbacks(
        win_info, preferences, cleaner=_clean_total_commander_path
    )


def _decode_xyplorer_reply(raw_bytes):
    if not raw_bytes:
        return None

    candidates = []
    if len(raw_bytes) >= 2 and len(raw_bytes) % 2 == 0:
        try:
            candidates.append(raw_bytes.decode("utf-16le", errors="ignore"))
        except Exception:
            pass
    try:
        candidates.append(raw_bytes.decode("utf-8", errors="ignore"))
    except Exception:
        pass
    try:
        candidates.append(raw_bytes.decode("mbcs", errors="ignore"))
    except Exception:
        pass

    for text in candidates:
        path = _normalize_directory(text)
        if path:
            return path
    return None


def _query_xyplorer_path(win_info, preferences):
    hwnd = win_info["hwnd"]
    timeout_ms = min(1500, int(max(0.5, preferences.powershell_timeout) * 1000))

    reply = _send_copydata_and_wait_reply(
        hwnd,
        _XYPLORER_COPYDATA_RESOLVE_VAR,
        "<curpath>".encode("utf-16le"),
        timeout_ms=timeout_ms,
    )
    if reply:
        path = _decode_xyplorer_reply(reply[1])
        if path:
            return path

    reply = _send_copydata_and_wait_reply(
        hwnd,
        _XYPLORER_COPYDATA_EXEC_SCRIPT,
        lambda our_hwnd: f'::copydata {our_hwnd}, "<curpath>";'.encode("utf-16le"),
        timeout_ms=timeout_ms,
    )
    if reply:
        path = _decode_xyplorer_reply(reply[1])
        if path:
            return path

    return _query_generic_fallbacks(win_info, preferences)


def _find_dopusrt_executable(dopus_exe_path):
    candidates = []
    if dopus_exe_path:
        candidates.append(os.path.join(os.path.dirname(dopus_exe_path), "dopusrt.exe"))

    which_path = shutil.which("dopusrt.exe")
    if which_path:
        candidates.append(which_path)

    for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(env_key)
        if root:
            candidates.append(
                os.path.join(root, "GPSoftware", "Directory Opus", "dopusrt.exe")
            )

    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def _extract_path_from_dopus_xml(xml_text, target_hwnd=0):
    if not xml_text or not xml_text.strip():
        return None

    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff"))
    except ET.ParseError:
        return None

    path_nodes = root.findall(".//path")
    if not path_nodes:
        return None

    matching = []
    if target_hwnd:
        matching = [
            node
            for node in path_nodes
            if _parse_hwnd(node.attrib.get("lister")) == target_hwnd
        ]

    if not matching:
        matching = [
            node for node in path_nodes if node.attrib.get("active_lister") == "1"
        ]
    if not matching:
        matching = path_nodes

    def priority(node):
        is_source = node.attrib.get("tab_state") == "1"
        is_active_tab = node.attrib.get("active_tab") not in (None, "", "0")
        return (0 if is_source else 1, 0 if is_active_tab else 1)

    for node in sorted(matching, key=priority):
        for raw in (node.text, node.attrib.get("display_path")):
            path = _normalize_directory(raw)
            if path:
                return path
    return None


def _query_dopus_path(win_info, preferences):
    dopusrt = _find_dopusrt_executable(win_info.get("exe_path", ""))
    if dopusrt:
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".xml", delete=False
            ) as tmp_file:
                tmp_path = tmp_file.name

            _run_hidden_subprocess(
                [dopusrt, "/info", f"{tmp_path},paths"],
                timeout=preferences.powershell_timeout,
            )
            if os.path.isfile(tmp_path):
                with open(tmp_path, "r", encoding="utf-8", errors="replace") as xml_file:
                    path = _extract_path_from_dopus_xml(
                        xml_file.read(), target_hwnd=win_info["hwnd"]
                    )
                    if path:
                        return path
        except OSError:
            pass
        finally:
            if tmp_path and os.path.isfile(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    return _query_generic_fallbacks(win_info, preferences)


def _get_explorer_active_tab_hwnd(w32, explorer_hwnd):
    tabs = []
    after = None
    for _ in range(128):
        child = w32.user32.FindWindowExW(
            explorer_hwnd, after, "ShellTabWindowClass", None
        )
        if not child:
            break
        child_int = int(child)
        tabs.append(child_int)
        after = child

    if len(tabs) <= 1:
        return 0

    for tab_hwnd in tabs:
        if w32.user32.IsWindowVisible(tab_hwnd):
            return tab_hwnd
    return tabs[0]


def _query_explorer_windows_map(explorer_hwnds, timeout):
    w32 = _win32()
    if w32 is None or not explorer_hwnds:
        return {}

    tab_map = {
        str(hwnd): _get_explorer_active_tab_hwnd(w32, hwnd)
        for hwnd in explorer_hwnds
    }
    data = _run_powershell_json(
        _EXPLORER_WINDOWS_SCRIPT,
        ["-TabMapJson", json.dumps(tab_map, separators=(",", ":"))],
        timeout=timeout,
    )
    if data is None:
        return {}
    if isinstance(data, dict):
        data = [data]

    entries_by_hwnd = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        hwnd = _parse_hwnd(item.get("hwnd"))
        tab_hwnd = _parse_hwnd(item.get("tab_hwnd"))
        path = _normalize_directory(item.get("path"))
        if hwnd and path:
            entries_by_hwnd.setdefault(hwnd, []).append((tab_hwnd, path))

    resolved = {}
    for hwnd, items in entries_by_hwnd.items():
        expected_tab = tab_map.get(str(hwnd), 0)
        if expected_tab:
            matched = next((path for tab, path in items if tab == expected_tab), None)
            if matched:
                resolved[hwnd] = matched
                continue
        resolved[hwnd] = items[0][1]
    return resolved


def _query_explorer_path(win_info, explorer_cache, preferences):
    if not explorer_cache["queried"]:
        explorer_cache["queried"] = True
        explorer_cache["paths"] = _query_explorer_windows_map(
            explorer_cache["hwnds"], preferences.powershell_timeout
        )

    hwnd = win_info["hwnd"]
    path = explorer_cache["paths"].get(hwnd)
    if path:
        return path

    if getattr(preferences, "enable_uia_fallback", True):
        path = _query_uia_path(win_info, preferences)
        if path:
            return path

    return _extract_directory_from_text(win_info["title"])


def _query_clover_path(win_info, explorer_cache, preferences):
    w32 = _win32()
    if w32 is not None:
        embedded = []
        for child_hwnd in _enumerate_child_windows(w32, win_info["hwnd"]):
            if _get_class_name(w32, child_hwnd) in ("CabinetWClass", "ExploreWClass"):
                embedded.append(child_hwnd)

        if embedded:
            visible = [h for h in embedded if w32.user32.IsWindowVisible(h)] or embedded
            extra_map = _query_explorer_windows_map(
                visible, preferences.powershell_timeout
            )
            for child_hwnd in visible:
                if child_hwnd in extra_map:
                    return extra_map[child_hwnd]

    return _query_generic_fallbacks(win_info, preferences)


def _query_win32_child_controls_path(win_info, cleaner=None, only_focused=False):
    w32 = _win32()
    if w32 is None:
        return None

    hwnd = win_info["hwnd"]
    tid = win_info.get("tid", 0)

    focused_ancestors = []
    if tid:
        gti = _GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(_GUITHREADINFO)
        if w32.user32.GetGUIThreadInfo(tid, ctypes.byref(gti)) and gti.hwndFocus:
            cur = int(gti.hwndFocus)
            for _ in range(4):
                if not cur or cur == hwnd:
                    break
                focused_ancestors.append(cur)
                parent = w32.user32.GetParent(cur)
                cur = int(parent) if parent else 0

    if only_focused and not focused_ancestors:
        return None

    children = _enumerate_child_windows(w32, hwnd)
    if not children:
        return None

    preferred_classes = (
        "edit",
        "combobox",
        "comboboxex32",
        "tedit",
        "tcombobox",
        "tpathpanel",
        "richedit",
    )

    def is_near_focus(child_hwnd):
        if not focused_ancestors:
            return False
        parent = w32.user32.GetParent(child_hwnd)
        parent_int = int(parent) if parent else 0
        return child_hwnd in focused_ancestors or parent_int in focused_ancestors

    def score_child(child_hwnd):
        cls = _get_class_name(w32, child_hwnd).lower()
        is_visible = bool(w32.user32.IsWindowVisible(child_hwnd))
        is_edit_like = any(token in cls for token in preferred_classes)
        return (
            0 if is_near_focus(child_hwnd) else 1,
            0 if (is_visible and is_edit_like) else (1 if is_edit_like else 2),
        )

    ordered = [h for h in children if is_near_focus(h)] if only_focused else children
    ordered = sorted(ordered, key=score_child)
    # Cap inspection count to stay snappy even on complex windows.
    for child_hwnd in ordered[:80]:
        cls = _get_class_name(w32, child_hwnd).lower()
        if not any(token in cls for token in preferred_classes) and not w32.user32.IsWindowVisible(
            child_hwnd
        ):
            continue
        text = _get_window_text_cross_process(w32, child_hwnd, timeout_ms=150)
        if not text:
            continue
        path = _extract_directory_from_text(text, cleaner=cleaner)
        if path:
            return path
    return None


def _query_uia_path(win_info, preferences, cleaner=None):
    w32 = _win32()
    hwnd = win_info["hwnd"]
    target_hwnds = [hwnd]

    # WinUI 3 apps (e.g. Files) may host controls inside a DesktopWindowXamlSource child HWND.
    if w32 is not None:
        for child_hwnd in _enumerate_child_windows(w32, hwnd):
            cls = _get_class_name(w32, child_hwnd)
            if cls in ("DesktopWindowXamlSource", "InputSiteWindowClass"):
                target_hwnds.append(child_hwnd)
                if len(target_hwnds) >= 6:
                    break

    data = _run_powershell_json(
        _UIA_PATH_SCRIPT,
        ["-TargetsJson", json.dumps(target_hwnds, separators=(",", ":"))],
        timeout=preferences.powershell_timeout,
    )
    if data is None:
        return None
    if isinstance(data, dict):
        data = [data]

    for item in data:
        if not isinstance(item, dict):
            continue
        for candidate in item.get("candidates") or ():
            path = _extract_directory_from_text(candidate, cleaner=cleaner)
            if path:
                return path
    return None


def _query_generic_fallbacks(win_info, preferences, cleaner=None):
    if not getattr(preferences, "enable_uia_fallback", True):
        return _extract_directory_from_text(win_info["title"], cleaner=cleaner)

    # Prefer the focused pane's address control when available, then window title,
    # then other child controls, then UI Automation.
    focused_path = _query_win32_child_controls_path(
        win_info, cleaner=cleaner, only_focused=True
    )
    if focused_path:
        return focused_path

    title_path = _extract_directory_from_text(win_info["title"], cleaner=cleaner)
    if title_path:
        return title_path

    child_path = _query_win32_child_controls_path(win_info, cleaner=cleaner)
    if child_path:
        return child_path

    return _query_uia_path(win_info, preferences, cleaner=cleaner)


def _resolve_candidate_path(candidate, explorer_cache, preferences):
    kind = candidate["kind"]
    win_info = candidate["win"]

    if kind == "explorer":
        return _query_explorer_path(win_info, explorer_cache, preferences)
    if kind == "arke":
        return _query_arke_path(win_info, preferences)
    if kind in ("onecommander", "files_app"):
        path = _query_uia_path(win_info, preferences)
        if path:
            return path
        return _query_generic_fallbacks(win_info, preferences)
    if kind == "dopus":
        return _query_dopus_path(win_info, preferences)
    if kind == "totalcmd":
        return _query_totalcmd_path(win_info, preferences)
    if kind == "xyplorer":
        return _query_xyplorer_path(win_info, preferences)
    if kind == "clover":
        return _query_clover_path(win_info, explorer_cache, preferences)
    return _query_generic_fallbacks(win_info, preferences)


def _current_file_manager_target(preferences):
    if not _is_windows():
        return None, None

    foreground, minimized = _enumerate_top_windows()
    custom_processes = _parse_custom_processes(preferences)

    ordered_windows = foreground + minimized if preferences.prefer_frontmost_explorer else (
        sorted(foreground, key=lambda item: item["hwnd"])
        + sorted(minimized, key=lambda item: item["hwnd"])
    )

    candidates = []
    explorer_hwnds = []
    for win_info in ordered_windows:
        classified = _classify_window(win_info, preferences, custom_processes)
        if classified is None:
            continue
        kind, label = classified
        candidates.append({"kind": kind, "label": label, "win": win_info})
        if kind == "explorer":
            explorer_hwnds.append(win_info["hwnd"])

    if not candidates:
        return None, None

    explorer_cache = {
        "queried": False,
        "hwnds": explorer_hwnds,
        "paths": {},
    }

    for candidate in candidates:
        path = _resolve_candidate_path(candidate, explorer_cache, preferences)
        if path:
            return path, candidate["label"]

    return None, None


def _current_explorer_path(preferences):
    path, _source = _current_file_manager_target(preferences)
    return path


def _path_for_blender(path):
    directory = os.path.abspath(os.path.expandvars(os.path.expanduser(path)))
    return os.path.join(directory, "")


def _set_file_browser_directory(space, path):
    params = getattr(space, "params", None)
    if params is None:
        return False

    directory = _path_for_blender(path)
    current_value = getattr(params, "directory", "")

    try:
        if isinstance(current_value, bytes):
            params.directory = directory.encode("utf-8")
        else:
            params.directory = directory
    except TypeError:
        params.directory = directory.encode("utf-8")

    return True


def _point_in_polygon(x, y, polygon):
    inside = False
    last_x, last_y = polygon[-1]

    for next_x, next_y in polygon:
        crosses = (next_y > y) != (last_y > y)
        if crosses:
            slope = (last_x - next_x) / ((last_y - next_y) or 1e-6)
            edge_x = (y - next_y) * slope + next_x
            if x < edge_x:
                inside = not inside
        last_x, last_y = next_x, next_y

    return inside


def _make_png_bytes(width, height, pixels):
    def chunk(kind, data):
        payload = kind + data
        return (
            struct.pack(">I", len(data))
            + payload
            + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)
        )

    scanlines = bytearray()
    stride = width * 4
    for y in range(height):
        scanlines.append(0)
        start = y * stride
        scanlines.extend(pixels[start : start + stride])

    return b"".join(
        (
            b"\x89PNG\r\n\x1a\n",
            chunk(
                b"IHDR",
                struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0),
            ),
            chunk(b"IDAT", zlib.compress(bytes(scanlines), 9)),
            chunk(b"IEND", b""),
        )
    )


def _write_jump_icon_png(filepath, size=64):
    # A compact raster version of the user's curved jump-arrow SVG.
    polygon = (
        (7.0, 50.0),
        (10.0, 41.0),
        (15.5, 33.0),
        (23.5, 27.5),
        (33.5, 24.5),
        (42.0, 24.5),
        (42.0, 14.0),
        (59.5, 32.0),
        (42.0, 50.0),
        (42.0, 39.5),
        (33.0, 39.5),
        (25.0, 41.0),
        (18.5, 44.5),
        (12.0, 51.0),
        (8.5, 56.0),
    )
    samples = ((0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75))
    color = (232, 232, 232)
    pixels = bytearray(size * size * 4)

    for y in range(size):
        for x in range(size):
            coverage = sum(
                1
                for offset_x, offset_y in samples
                if _point_in_polygon(x + offset_x, y + offset_y, polygon)
            )
            if not coverage:
                continue

            index = (y * size + x) * 4
            alpha = int(255 * coverage / len(samples))
            pixels[index : index + 4] = bytes((*color, alpha))

    with open(filepath, "wb") as icon_file:
        icon_file.write(_make_png_bytes(size, size, pixels))


def _jump_icon_path():
    return os.path.join(tempfile.gettempdir(), "explorer_path_file_browser_sync_jump.png")


def _load_jump_icon():
    global _PREVIEW_COLLECTION

    if _PREVIEW_COLLECTION is not None:
        return

    try:
        icon_path = _jump_icon_path()
        _write_jump_icon_png(icon_path)
        previews = bpy.utils.previews.new()
        previews.load("jump_to_explorer_path", icon_path, "IMAGE")
        _PREVIEW_COLLECTION = previews
    except Exception:
        _PREVIEW_COLLECTION = None


def _unload_jump_icon():
    global _PREVIEW_COLLECTION

    if _PREVIEW_COLLECTION is not None:
        bpy.utils.previews.remove(_PREVIEW_COLLECTION)
        _PREVIEW_COLLECTION = None


def _jump_icon_value():
    if _PREVIEW_COLLECTION is None:
        return 0

    icon = _PREVIEW_COLLECTION.get("jump_to_explorer_path")
    return icon.icon_id if icon else 0


def _refresh_file_browser(window, screen, area, space):
    region = next((item for item in area.regions if item.type == "WINDOW"), None)
    if region is None:
        region = next((item for item in area.regions if item.type == "HEADER"), None)

    try:
        with bpy.context.temp_override(
            window=window,
            screen=screen,
            area=area,
            region=region,
            space_data=space,
        ):
            bpy.ops.file.refresh()
    except Exception:
        pass

    area.tag_redraw()


def _file_browser_entries():
    window_manager = bpy.context.window_manager
    if window_manager is None:
        return

    for window in window_manager.windows:
        screen = window.screen
        if screen is None:
            continue

        for area in screen.areas:
            if area.type != "FILE_BROWSER":
                continue

            space = area.spaces.active
            if getattr(space, "params", None) is None:
                continue

            key = (
                window.as_pointer(),
                screen.as_pointer(),
                area.as_pointer(),
                space.as_pointer(),
            )
            yield key, window, screen, area, space


def _sync_new_file_browsers(preferences):
    entries = list(_file_browser_entries())
    current_keys = {entry[0] for entry in entries}
    _SYNCED_FILE_BROWSERS.intersection_update(current_keys)

    new_entries = [entry for entry in entries if entry[0] not in _SYNCED_FILE_BROWSERS]
    if not new_entries:
        return

    path, _source = _current_file_manager_target(preferences)
    for key, window, screen, area, space in new_entries:
        if path and _set_file_browser_directory(space, path):
            _refresh_file_browser(window, screen, area, space)
        _SYNCED_FILE_BROWSERS.add(key)


def _timer():
    preferences = _addon_preferences()
    if preferences and preferences.auto_sync_on_open:
        _sync_new_file_browsers(preferences)
        return preferences.timer_interval
    return 0.75


class EXPLORERPATHSYNC_OT_go_to_explorer_path(bpy.types.Operator):
    bl_idname = "file.go_to_explorer_path"
    bl_label = "跳到文件管理器路径"
    bl_description = (
        "跳转到最前面的文件管理器窗口所在文件夹"
        "（支持 Windows 资源管理器、Arke、OneCommander 等）"
    )
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        return bool(context.area and context.area.type == "FILE_BROWSER")

    def execute(self, context):
        preferences = _addon_preferences()
        if preferences is None:
            self.report({"ERROR"}, "找不到插件偏好设置")
            return {"CANCELLED"}

        path, source_name = _current_file_manager_target(preferences)
        if not path:
            self.report({"WARNING"}, "没有找到可用的文件管理器文件夹")
            return {"CANCELLED"}

        space = context.space_data
        if not _set_file_browser_directory(space, path):
            self.report({"ERROR"}, "当前区域不是可跳转的文件浏览器")
            return {"CANCELLED"}

        window = context.window
        screen = context.screen
        area = context.area
        _refresh_file_browser(window, screen, area, space)
        if source_name:
            self.report({"INFO"}, f"已从 {source_name} 跳转到: {path}")
        else:
            self.report({"INFO"}, f"已跳转到: {path}")
        return {"FINISHED"}


class EXPLORERPATHSYNC_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__

    auto_sync_on_open: BoolProperty(
        name="打开文件浏览器时自动跳转",
        description="每次出现新的 Blender 文件浏览器时，自动跳到当前文件管理器路径",
        default=True,
    )
    show_header_button: BoolProperty(
        name="显示文件浏览器按钮",
        description="在文件浏览器顶部工具栏显示手动跳转按钮",
        default=True,
    )
    prefer_frontmost_explorer: BoolProperty(
        name="优先使用最前面的文件管理器窗口",
        description="打开多个文件管理器窗口时，选择 Windows 窗口层级最靠前的那个",
        default=True,
    )
    enable_third_party_managers: BoolProperty(
        name="识别第三方文件管理器",
        description=(
            "除 Windows 资源管理器外，同时识别 Arke、OneCommander、Files、"
            "Directory Opus、Total Commander、XYplorer 等软件"
        ),
        default=True,
    )
    enable_uia_fallback: BoolProperty(
        name="启用地址栏/UI 自动化回退识别",
        description="当专属接口未获取到路径时，尝试通过地址栏控件、UI 自动化与窗口标题提取路径",
        default=True,
    )
    custom_process_names: StringProperty(
        name="自定义文件管理器进程名",
        description="额外识别的进程名（逗号分隔，例如: myexplorer.exe, speedcommander.exe）",
        default="",
    )
    timer_interval: FloatProperty(
        name="检测间隔",
        description="检测新文件浏览器窗口的间隔，单位为秒",
        default=0.5,
        min=0.2,
        max=5.0,
        subtype="TIME",
    )
    powershell_timeout: FloatProperty(
        name="查询超时",
        description="查询外部文件管理器路径的最长等待时间，单位为秒",
        default=3.0,
        min=0.5,
        max=15.0,
        subtype="TIME",
    )

    def draw(self, _context):
        layout = self.layout
        layout.prop(self, "auto_sync_on_open")
        layout.prop(self, "show_header_button")
        layout.prop(self, "prefer_frontmost_explorer")
        layout.prop(self, "enable_third_party_managers")
        layout.prop(self, "enable_uia_fallback")
        layout.prop(self, "custom_process_names")
        layout.prop(self, "timer_interval")
        layout.prop(self, "powershell_timeout")

        box = layout.box()
        box.label(text="内置支持的文件管理软件:")
        box.label(
            text="Windows 资源管理器 / QTTabBar / Clover, Arke, OneCommander, Files",
        )
        box.label(
            text="Directory Opus, Total Commander, XYplorer, FreeCommander, Double Commander",
        )
        box.label(
            text="Q-Dir, Explorer++, Multi Commander, Tablacus Explorer, Altap Salamander, Unreal Commander",
        )


def _draw_file_browser_header_button(self, context):
    preferences = _addon_preferences()
    if preferences and not preferences.show_header_button:
        return
    if not context.area or context.area.type != "FILE_BROWSER":
        return

    row = self.layout.row(align=True)
    _draw_go_to_explorer_path_button(row)


def _draw_go_to_explorer_path_button(layout):
    icon_value = _jump_icon_value()
    if icon_value:
        layout.operator(
            EXPLORERPATHSYNC_OT_go_to_explorer_path.bl_idname,
            text="",
            icon_value=icon_value,
        )
    else:
        layout.operator(
            EXPLORERPATHSYNC_OT_go_to_explorer_path.bl_idname,
            text="",
            icon="FORWARD",
        )


def _is_option_region_visible(context, space):
    try:
        from bl_ui.space_filebrowser import is_option_region_visible

        return is_option_region_visible(context, space)
    except Exception:
        pass

    if not space.active_operator:
        return False

    for region in context.area.regions:
        if region.type == "TOOL_PROPS" and region.width <= 1:
            return False
    return True


def _directory_path_panel_type():
    panel_type = getattr(bpy.types, "FILEBROWSER_PT_directory_path", None)
    if panel_type is not None:
        return panel_type

    try:
        from bl_ui import space_filebrowser

        return getattr(space_filebrowser, "FILEBROWSER_PT_directory_path", None)
    except Exception:
        return None


def _draw_directory_path_with_explorer_button(self, context):
    layout = self.layout
    space = context.space_data
    params = space.params

    layout.scale_x = 1.3
    layout.scale_y = 1.3

    row = layout.row()
    flow = row.grid_flow(
        row_major=True,
        columns=0,
        even_columns=False,
        even_rows=False,
        align=False,
    )

    subrow = flow.row()

    nav_row = subrow.row(align=True)
    nav_row.operator("file.previous", text="", icon="BACK")
    nav_row.operator("file.next", text="", icon="FORWARD")
    nav_row.operator("file.parent", text="", icon="FILE_PARENT")
    nav_row.operator("file.refresh", text="", icon="FILE_REFRESH")

    new_folder_row = subrow.row()
    new_folder_row.operator_context = "EXEC_DEFAULT"
    new_folder_row.operator("file.directory_new", icon="NEWFOLDER", text="").confirm = False

    preferences = _addon_preferences()
    if preferences is None or preferences.show_header_button:
        sync_row = subrow.row()
        sync_row.operator_context = "EXEC_DEFAULT"
        _draw_go_to_explorer_path_button(sync_row)

    subrow.template_file_select_path(params)

    subrow = flow.row()
    search_row = subrow.row()
    search_row.scale_x = 0.6
    search_row.prop(params, "filter_search", text="", icon="VIEWZOOM")

    display_row = subrow.row(align=True)
    display_row.prop(params, "display_type", expand=True, icon_only=True)
    display_row.popover("FILEBROWSER_PT_display", text="")

    filter_row = subrow.row(align=True)
    filter_row.prop(
        params,
        "use_filter",
        toggle=True,
        icon=("FILTER_FILLED" if params.use_filter else "FILTER"),
        icon_only=True,
    )
    filter_row.popover("FILEBROWSER_PT_filter", text="")

    if space.active_operator:
        subrow.operator(
            "screen.region_toggle",
            text="",
            icon="PREFERENCES",
            depress=_is_option_region_visible(context, space),
        ).region_type = "TOOL_PROPS"


def _patch_directory_path_panel():
    global _DIRECTORY_PATH_DRAW_PATCHED
    global _ORIGINAL_DIRECTORY_PATH_DRAW

    panel_type = _directory_path_panel_type()
    if panel_type is None or _DIRECTORY_PATH_DRAW_PATCHED:
        return False

    _ORIGINAL_DIRECTORY_PATH_DRAW = panel_type.draw
    panel_type.draw = _draw_directory_path_with_explorer_button
    _DIRECTORY_PATH_DRAW_PATCHED = True
    return True


def _restore_directory_path_panel():
    global _DIRECTORY_PATH_DRAW_PATCHED
    global _ORIGINAL_DIRECTORY_PATH_DRAW

    panel_type = _directory_path_panel_type()
    if panel_type is not None and _DIRECTORY_PATH_DRAW_PATCHED and _ORIGINAL_DIRECTORY_PATH_DRAW:
        panel_type.draw = _ORIGINAL_DIRECTORY_PATH_DRAW

    _ORIGINAL_DIRECTORY_PATH_DRAW = None
    _DIRECTORY_PATH_DRAW_PATCHED = False


_CLASSES = (
    EXPLORERPATHSYNC_OT_go_to_explorer_path,
    EXPLORERPATHSYNC_AddonPreferences,
)


def register():
    global _HEADER_DRAW_REGISTERED

    for cls in _CLASSES:
        bpy.utils.register_class(cls)

    _load_jump_icon()

    if not _patch_directory_path_panel():
        header_type = getattr(bpy.types, "FILEBROWSER_HT_header", None)
    else:
        header_type = None

    if header_type is not None:
        header_type.prepend(_draw_file_browser_header_button)
        _HEADER_DRAW_REGISTERED = True

    if not bpy.app.timers.is_registered(_timer):
        bpy.app.timers.register(_timer, first_interval=0.5, persistent=True)


def unregister():
    global _HEADER_DRAW_REGISTERED

    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)

    _restore_directory_path_panel()
    _unload_jump_icon()

    if _HEADER_DRAW_REGISTERED:
        header_type = getattr(bpy.types, "FILEBROWSER_HT_header", None)
        if header_type is not None:
            try:
                header_type.remove(_draw_file_browser_header_button)
            except (ReferenceError, ValueError):
                pass
        _HEADER_DRAW_REGISTERED = False

    _SYNCED_FILE_BROWSERS.clear()

    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
