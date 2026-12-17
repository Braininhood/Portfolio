"""Desktop dashboard for local system monitoring."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from collections import deque
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from urllib.parse import quote

import customtkinter as ctk
import psutil

from system import SystemMonitor

try:
    import ctypes
    from ctypes import wintypes
except ImportError:  # pragma: no cover - ctypes ships with CPython on Windows
    ctypes = None
    wintypes = None

# CustomTkinter reads these as (light, dark) and follows the appearance mode.
BG = ("#f3f5f8", "#0e1116")
SIDEBAR = ("#ffffff", "#12161c")
CARD = ("#ffffff", "#181d26")
BORDER = ("#d5dce6", "#2a3140")
TRACK = ("#e4eaf1", "#2a3140")
TEXT = ("#1b2430", "#e8edf4")
MUTED = ("#5d6b7c", "#93a0b4")
ACCENT = ("#2563eb", "#4c8dff")
ACCENT_SOFT = ("#dbe7ff", "#1a3358")
OK = ("#17803d", "#3fb950")
OK_SOFT = ("#e5f6ea", "#14281c")
WARN = ("#b45309", "#d29922")
DANGER = ("#c2413b", "#f85149")
DANGER_SOFT = ("#fde8e6", "#3a1d24")
PURPLE = ("#6d28d9", "#a78bfa")
HOVER = ("#e7edf5", "#1c2430")
SELECTED_TEXT = ("#10233f", "#ffffff")
FILL_CPU = ("#dbe7ff", "#163056")
FILL_MEM = ("#efe6ff", "#2a2150")
FILL_DOWN = ("#d9f5e4", "#143224")
HEAVY_BYTES = 500 * 1024 * 1024
LEAK_GROWTH = 64 * 1024 * 1024

ELEVATED_USERS = {
    "root",
    "system",
    "nt authority\\system",
    "local service",
    "network service",
    "nt authority\\local service",
    "nt authority\\network service",
}

NAV = (
    ("overview", "Overview"),
    ("processes", "Processes"),
    ("network", "Network"),
    ("investigate", "Investigate"),
    ("alerts", "Alerts"),
    ("memory", "Memory"),
)

PROCESS_ATTRS = (
    "pid",
    "name",
    "username",
    "exe",
    "memory_info",
)

if os.name == "nt" and ctypes is not None:
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _advapi32.GetTokenInformation.restype = wintypes.BOOL
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _TOKEN_QUERY = 0x0008
    _TOKEN_ELEVATION = 20


def format_bytes(num: float) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def format_rate(num: float) -> str:
    value = float(num)
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if abs(value) < 1024 or unit == "GB/s":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB/s"


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def pick(color):
    """Resolve a (light, dark) color for Tk widgets that cannot do it themselves."""
    if isinstance(color, tuple):
        mode = str(ctk.get_appearance_mode()).lower()
        return color[0] if mode == "light" else color[1]
    return color


def shorten(text: str, limit: int = 36) -> str:
    text = text or "—"
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def token_elevated(pid: int) -> bool | None:
    """Return whether one Windows process token is elevated."""
    if os.name != "nt" or ctypes is None:
        return None
    process = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return None
    token = wintypes.HANDLE()
    opened = False
    try:
        opened = bool(_advapi32.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)))
        if not opened:
            return None
        elevation = wintypes.DWORD()
        returned = wintypes.DWORD()
        ok = _advapi32.GetTokenInformation(
            token,
            _TOKEN_ELEVATION,
            ctypes.byref(elevation),
            ctypes.sizeof(elevation),
            ctypes.byref(returned),
        )
        if not ok:
            return None
        return bool(elevation.value)
    except Exception:
        return None
    finally:
        if opened:
            _kernel32.CloseHandle(token)
        _kernel32.CloseHandle(process)


def running_as_admin() -> bool:
    if os.name == "nt" and ctypes is not None:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    if hasattr(os, "geteuid"):
        return os.geteuid() == 0
    return False


def relaunch_elevated() -> bool:
    """Ask Windows or the desktop session to start this dashboard with full rights."""
    script = os.path.abspath(__file__)
    try:
        if os.name == "nt" and ctypes is not None:
            result = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, f'"{script}"', None, 1)
            return int(result) > 32
        if sys.platform == "darwin":
            subprocess.Popen(
                ["osascript", "-e", f'do shell script "{sys.executable} \\"{script}\\"" with administrator privileges']
            )
            return True
        if shutil_which("pkexec"):
            subprocess.Popen(["pkexec", sys.executable, script])
            return True
        if shutil_which("sudo"):
            subprocess.Popen(["sudo", "-A", sys.executable, script])
            return True
    except (OSError, subprocess.SubprocessError):
        return False
    return False


def shutil_which(name: str) -> str | None:
    from shutil import which

    return which(name)


def image_path(pid: int) -> str:
    """Read an executable path with the smallest Windows access right that can succeed."""
    if os.name == "nt" and ctypes is not None:
        handle = _kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return buffer.value
            return ""
        finally:
            _kernel32.CloseHandle(handle)
    try:
        return psutil.Process(pid).exe() or ""
    except (psutil.Error, OSError):
        return ""


def tcp_usage() -> tuple[dict[int, dict], bool]:
    """Map each process to its TCP connections and, when allowed, byte totals.

    Byte totals require permission to turn on Windows TCP statistics. Connection
    counts are still returned when that permission is missing.
    """
    if os.name != "nt" or ctypes is None:
        return _tcp_usage_portable(), False

    iphlpapi = ctypes.WinDLL("iphlpapi")
    iphlpapi.GetExtendedTcpTable.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_ulong,
    ]
    iphlpapi.GetExtendedTcpTable.restype = ctypes.c_ulong

    class OwnerRow(ctypes.Structure):
        _fields_ = [
            ("dwState", wintypes.DWORD),
            ("dwLocalAddr", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("dwRemoteAddr", wintypes.DWORD),
            ("dwRemotePort", wintypes.DWORD),
            ("dwOwningPid", wintypes.DWORD),
        ]

    class TcpRow(ctypes.Structure):
        _fields_ = [
            ("dwState", wintypes.DWORD),
            ("dwLocalAddr", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("dwRemoteAddr", wintypes.DWORD),
            ("dwRemotePort", wintypes.DWORD),
        ]

    class DataRw(ctypes.Structure):
        _fields_ = [("EnableCollection", ctypes.c_ubyte)]

    class DataRod(ctypes.Structure):
        _fields_ = [
            ("DataBytesOut", ctypes.c_uint64),
            ("DataSegsOut", ctypes.c_uint64),
            ("DataBytesIn", ctypes.c_uint64),
            ("DataSegsIn", ctypes.c_uint64),
            ("SegsOut", ctypes.c_uint64),
            ("SegsIn", ctypes.c_uint64),
            ("SoftErrors", ctypes.c_ulong),
            ("SoftErrorReason", ctypes.c_ulong),
            ("SndUna", ctypes.c_ulong),
            ("SndNxt", ctypes.c_ulong),
            ("SndMax", ctypes.c_ulong),
            ("ThruBytesAcked", ctypes.c_uint64),
            ("RcvNxt", ctypes.c_ulong),
            ("ThruBytesReceived", ctypes.c_uint64),
        ]

    iphlpapi.SetPerTcpConnectionEStats.argtypes = [
        ctypes.POINTER(TcpRow),
        ctypes.c_int,
        ctypes.POINTER(DataRw),
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    iphlpapi.SetPerTcpConnectionEStats.restype = ctypes.c_ulong
    iphlpapi.GetPerTcpConnectionEStats.argtypes = [
        ctypes.POINTER(TcpRow),
        ctypes.c_int,
        ctypes.POINTER(DataRw),
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.POINTER(DataRod),
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    iphlpapi.GetPerTcpConnectionEStats.restype = ctypes.c_ulong

    size = wintypes.DWORD(0)
    iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, 2, 5, 0)
    if not size.value:
        return {}, True
    buffer = ctypes.create_string_buffer(size.value)
    if iphlpapi.GetExtendedTcpTable(buffer, ctypes.byref(size), False, 2, 5, 0) != 0:
        return {}, True
    count = ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD)).contents.value
    row_size = ctypes.sizeof(OwnerRow)
    base = ctypes.sizeof(wintypes.DWORD)
    usage: dict[int, dict] = {}
    denied = False
    for index in range(count):
        start = base + index * row_size
        row = OwnerRow.from_buffer_copy(buffer[start : start + row_size])
        pid = int(row.dwOwningPid)
        if not pid:
            continue
        item = usage.setdefault(pid, {"connections": 0, "recv": 0, "sent": 0, "measured": 0, "peers": []})
        item["connections"] += 1
        try:
            peer = socket.inet_ntoa(row.dwRemoteAddr.to_bytes(4, "little"))
        except OSError:
            peer = ""
        if peer and peer not in {"0.0.0.0", "127.0.0.1"} and peer not in item["peers"] and len(item["peers"]) < 3:
            item["peers"].append(peer)
        if not running_as_admin():
            denied = True
            continue
        tcp_row = TcpRow(row.dwState, row.dwLocalAddr, row.dwLocalPort, row.dwRemoteAddr, row.dwRemotePort)
        toggle = DataRw(1)
        enabled = iphlpapi.SetPerTcpConnectionEStats(
            ctypes.byref(tcp_row), 1, ctypes.byref(toggle), 0, ctypes.sizeof(toggle), 0
        )
        if enabled != 0:
            denied = True
            continue
        rod = DataRod()
        read = iphlpapi.GetPerTcpConnectionEStats(
            ctypes.byref(tcp_row),
            1,
            ctypes.byref(toggle),
            0,
            ctypes.sizeof(toggle),
            None,
            0,
            0,
            ctypes.byref(rod),
            0,
            ctypes.sizeof(rod),
        )
        if read == 0:
            item["recv"] += int(rod.DataBytesIn)
            item["sent"] += int(rod.DataBytesOut)
            item["measured"] += 1
    return usage, denied and not any(item["measured"] for item in usage.values())


def _tcp_usage_portable() -> dict[int, dict]:
    usage: dict[int, dict] = {}
    try:
        connections = psutil.net_connections(kind="tcp")
    except (psutil.Error, OSError):
        return usage
    for conn in connections:
        if not conn.pid:
            continue
        item = usage.setdefault(conn.pid, {"connections": 0, "recv": 0, "sent": 0, "measured": 0, "peers": []})
        item["connections"] += 1
        remote = getattr(conn, "raddr", None)
        peer = getattr(remote, "ip", "") if remote else ""
        if peer and not peer.startswith("127.") and peer not in item["peers"] and len(item["peers"]) < 3:
            item["peers"].append(peer)
    return usage


def reveal_path(path: str) -> str | None:
    """Open a file's folder, or the folder itself, in the system file manager."""
    if not path:
        return "This process has no readable path."
    target = path
    if not os.path.exists(target):
        target = os.path.dirname(path)
    if not target or not os.path.exists(target):
        return "That folder is not on this computer."
    try:
        if os.name == "nt":
            if os.path.isfile(path):
                subprocess.Popen(["explorer", f"/select,{os.path.normpath(path)}"])
            else:
                os.startfile(target)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            if os.path.isfile(path):
                subprocess.Popen(["open", "-R", path])
            else:
                subprocess.Popen(["open", target])
        else:
            folder = target if os.path.isdir(target) else os.path.dirname(target)
            subprocess.Popen(["xdg-open", folder])
    except OSError as exc:
        return str(exc)
    return None


WINDOWS_PARTS = {
    "system",
    "system idle process",
    "idle",
    "registry",
    "memcompression",
    "secure system",
    "memory compression",
}


def is_windows_component(name: str, pid: int) -> bool:
    """True for kernel pieces that have no program file, same as Task Manager."""
    return pid in {0, 4} or (name or "").lower() in WINDOWS_PARTS


def set_efficiency_mode(pid: int, enabled: bool) -> str | None:
    """Ask Windows to throttle a process the way Task Manager's Efficiency mode does."""
    if os.name != "nt" or ctypes is None:
        return "Efficiency mode is a Windows feature."

    class Throttle(ctypes.Structure):
        _fields_ = [
            ("Version", wintypes.ULONG),
            ("ControlMask", wintypes.ULONG),
            ("StateMask", wintypes.ULONG),
        ]

    _kernel32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _kernel32.SetProcessInformation.restype = wintypes.BOOL
    handle = _kernel32.OpenProcess(0x0200, False, pid)
    if not handle:
        return "Windows did not allow efficiency mode for this process."
    try:
        state = Throttle(1, 1, 1 if enabled else 0)
        if not _kernel32.SetProcessInformation(handle, 4, ctypes.byref(state), ctypes.sizeof(state)):
            return "Windows refused efficiency mode for this process."
    finally:
        _kernel32.CloseHandle(handle)
    return None


def show_file_properties(path: str) -> str | None:
    """Open the same file Properties window Task Manager opens."""
    if not path or not os.path.exists(path):
        return "This process has no file, so it has no Properties window."
    if os.name != "nt" or ctypes is None:
        message = reveal_path(path)
        return message

    class ShellInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", ctypes.c_ulong),
            ("hwnd", wintypes.HWND),
            ("lpVerb", ctypes.c_wchar_p),
            ("lpFile", ctypes.c_wchar_p),
            ("lpParameters", ctypes.c_wchar_p),
            ("lpDirectory", ctypes.c_wchar_p),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", ctypes.c_wchar_p),
            ("hKeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    info = ShellInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x0000000C
    info.lpVerb = "properties"
    info.lpFile = path
    info.nShow = 1
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        return "Windows did not open Properties for this file."
    return None


def write_minidump(pid: int, path: str) -> str | None:
    """Write a normal process dump, the same file Task Manager offers."""
    if os.name != "nt" or ctypes is None:
        return "Memory dumps are a Windows feature."
    handle = _kernel32.OpenProcess(0x0410, False, pid)
    if not handle:
        return "Windows did not allow a dump of this process. Restart as administrator and try again."
    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    invalid = wintypes.HANDLE(-1).value
    dump_file = _kernel32.CreateFileW(path, 0x40000000, 0, None, 2, 0x80, None)
    if not dump_file or dump_file == invalid:
        _kernel32.CloseHandle(handle)
        return "Could not create the dump file."
    try:
        dbghelp = ctypes.WinDLL("dbghelp")
        dbghelp.MiniDumpWriteDump.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.HANDLE,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        dbghelp.MiniDumpWriteDump.restype = wintypes.BOOL
        if not dbghelp.MiniDumpWriteDump(handle, pid, dump_file, 0, None, None, None):
            return "Windows refused the dump for this process."
    finally:
        _kernel32.CloseHandle(dump_file)
        _kernel32.CloseHandle(handle)
    return None


def handle_count(proc: psutil.Process) -> int | None:
    try:
        if os.name == "nt":
            return int(proc.num_handles())
        return int(proc.num_fds())
    except (psutil.Error, AttributeError, OSError):
        return None


def looks_like_leak(history: deque) -> bool:
    """True when resident memory keeps climbing across several samples."""
    if len(history) < 4:
        return False
    growth = history[-1] - history[0]
    if growth < LEAK_GROWTH:
        return False
    steps = list(history)
    rises = sum(1 for earlier, later in zip(steps, steps[1:]) if later >= earlier - (1024 * 1024))
    return rises >= (len(steps) - 1) * 0.75


def cache_bytes(memory) -> tuple[int | None, str]:
    """Return file-cache size and a short note. Windows uses the system cache."""
    cached = int(getattr(memory, "cached", 0) or 0)
    buffers = int(getattr(memory, "buffers", 0) or 0)
    if cached or buffers:
        return cached + buffers, "Page cache and kernel buffers"
    if os.name != "nt" or ctypes is None:
        return None, "This system does not publish a cache counter here."
    try:
        class PerformanceInfo(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("CommitTotal", ctypes.c_size_t),
                ("CommitLimit", ctypes.c_size_t),
                ("CommitPeak", ctypes.c_size_t),
                ("PhysicalTotal", ctypes.c_size_t),
                ("PhysicalAvailable", ctypes.c_size_t),
                ("SystemCache", ctypes.c_size_t),
                ("KernelTotal", ctypes.c_size_t),
                ("KernelPaged", ctypes.c_size_t),
                ("KernelNonpaged", ctypes.c_size_t),
                ("PageSize", ctypes.c_size_t),
                ("HandleCount", wintypes.DWORD),
                ("ProcessCount", wintypes.DWORD),
                ("ThreadCount", wintypes.DWORD),
            ]

        psapi = ctypes.WinDLL("psapi")
        psapi.GetPerformanceInfo.argtypes = [ctypes.POINTER(PerformanceInfo), wintypes.DWORD]
        psapi.GetPerformanceInfo.restype = wintypes.BOOL
        info = PerformanceInfo()
        info.cb = ctypes.sizeof(info)
        if not psapi.GetPerformanceInfo(ctypes.byref(info), info.cb):
            return None, "Windows did not return the system cache."
        return int(info.SystemCache) * int(info.PageSize), "Windows system cache"
    except Exception:
        return None, "Windows did not return the system cache."


def query_gpus() -> tuple[list[dict], str]:
    """Read NVIDIA GPUs. Integrated GPUs are not exposed by this path."""
    command = [
        "nvidia-smi",
        "--query-gpu=name,utilization.gpu,utilization.memory,memory.used,memory.total,temperature.gpu",
        "--format=csv,noheader,nounits",
    ]
    kwargs = {"capture_output": True, "text": True, "timeout": 2}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(command, **kwargs)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return [], "No NVIDIA driver tool on this computer. Integrated GPUs are not shown."
    if completed.returncode != 0:
        return [], "The GPU tool returned no devices."
    gpus = []
    for line in completed.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 6:
            continue

        def number(value: str) -> float | None:
            try:
                return float(value)
            except ValueError:
                return None

        used = number(parts[3])
        total = number(parts[4])
        gpus.append(
            {
                "name": parts[0] or "GPU",
                "util": number(parts[1]),
                "mem_util": number(parts[2]),
                "mem_used": int((used or 0) * 1024 * 1024),
                "mem_total": int((total or 0) * 1024 * 1024),
                "temp": number(parts[5]),
            }
        )
    if not gpus:
        return [], "The GPU tool returned no devices."
    return gpus, ""


class Sparkline(tk.Canvas):
    def __init__(self, master, color, fill, ymax: float | None = None, formatter=None, **kwargs):
        height = kwargs.pop("height", 150)
        self._bg = kwargs.pop("bg", CARD)
        super().__init__(
            master,
            height=height,
            bg=pick(self._bg),
            highlightthickness=0,
            bd=0,
        )
        self.color = color
        self.fill = fill
        self.ymax = ymax
        self.formatter = formatter
        self.values: list[float] = []
        self.bind("<Configure>", lambda _event: self.redraw())

    def set_values(self, values) -> None:
        self.values = list(values)
        self.redraw()

    def apply_theme(self) -> None:
        self.configure(bg=pick(self._bg))
        self.redraw()

    def redraw(self) -> None:
        self.delete("all")
        width = self.winfo_width()
        height = self.winfo_height()
        if width < 20 or height < 20:
            return
        if len(self.values) < 2:
            self.create_text(
                width / 2,
                height / 2,
                text="Waiting for samples",
                fill=pick(MUTED),
                font=("Segoe UI", 10),
            )
            return

        pad_l, pad_r, pad_t, pad_b = 46, 10, 10, 10
        peak = max(self.values)
        ymax = self.ymax if self.ymax else max(peak * 1.15, 1)
        plot_w = width - pad_l - pad_r
        plot_h = height - pad_t - pad_b

        for frac in (1, 0.5, 0):
            y = pad_t + (1 - frac) * plot_h
            self.create_line(pad_l, y, width - pad_r, y, fill=pick(BORDER))
            label_value = ymax * frac
            label = self.formatter(label_value) if self.formatter else f"{label_value:.0f}"
            self.create_text(pad_l - 6, y, text=label, fill=pick(MUTED), anchor="e", font=("Segoe UI", 8))

        points = []
        last = len(self.values) - 1
        for index, value in enumerate(self.values):
            x = pad_l + plot_w * (index / last)
            clamped = min(max(value, 0), ymax)
            y = pad_t + plot_h * (1 - clamped / ymax)
            points.append((x, y))

        polygon = [points[0][0], pad_t + plot_h]
        for x, y in points:
            polygon.extend((x, y))
        polygon.extend((points[-1][0], pad_t + plot_h))
        self.create_polygon(polygon, fill=pick(self.fill), outline="")
        line = pick(self.color)
        for start, end in zip(points, points[1:]):
            self.create_line(*start, *end, fill=line, width=2, smooth=True)


class MetricCard(ctk.CTkFrame):
    def __init__(self, master, title: str, color: str, fonts: dict):
        super().__init__(master, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        self.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(self, text=title, text_color=MUTED, font=fonts["small"]).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 0)
        )
        self.value = ctk.CTkLabel(self, text="—", text_color=TEXT, font=fonts["value"])
        self.value.grid(row=1, column=0, sticky="w", padx=16, pady=(2, 0))
        self.sub = ctk.CTkLabel(self, text=" ", text_color=MUTED, font=fonts["small"])
        self.sub.grid(row=2, column=0, sticky="w", padx=16, pady=(0, 10))
        self.bar = ctk.CTkProgressBar(
            self, height=7, corner_radius=4, progress_color=color, fg_color=TRACK
        )
        self.bar.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 16))
        self.bar.set(0)

    def update_metric(self, percent: float | None, value: str, subtitle: str) -> None:
        self.value.configure(text=value)
        self.sub.configure(text=subtitle)
        if percent is None:
            self.bar.set(0)
        else:
            self.bar.set(max(0.0, min(percent / 100, 1.0)))


class MonitorDashboard(ctk.CTk):
    def __init__(self):
        super().__init__(fg_color=BG)
        self.title("System Monitor")
        self.geometry("1280x800")
        self.minsize(1100, 700)
        if os.name == "nt" and ctypes is not None:
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SystemMonitor.Dashboard")
            except Exception:
                pass

        self.monitor = SystemMonitor()
        self.interval = 1.0
        self.page = "overview"
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._snapshot = None
        self._error = ""
        self._seen_ts = None
        self._hist_ts = None
        self._hist_cpu: deque[float] = deque(maxlen=60)
        self._hist_mem: deque[float] = deque(maxlen=60)
        self._hist_down: deque[float] = deque(maxlen=60)
        self._hist_up: deque[float] = deque(maxlen=60)
        self._processes: list[dict] = []
        self._row_by_pid: dict[int, dict] = {}
        self._warnings: list[str] = []
        self._seen_pids: set[int] | None = None
        self._new_until: dict[int, float] = {}
        self._prev_net = None
        self._prev_net_time = None
        self._prev_nic: dict = {}
        self._prev_nic_time = None
        self._heavy = {
            "processes": [],
            "listeners": [],
            "established": 0,
            "listening": 0,
            "connections_limited": False,
            "traffic": [],
            "traffic_limited": not running_as_admin(),
        }
        self._traffic_prev: dict[int, tuple[int, int]] = {}
        self._traffic_prev_time: float | None = None
        self._io_prev: dict[int, int] = {}
        self._io_prev_time: float | None = None
        self._efficient: set[int] = set()
        self._proc_cache: dict[int, psutil.Process] = {}
        self._rss_track: dict[int, deque] = {}
        self._handle_track: dict[int, deque] = {}
        self._gpus: list[dict] = []
        self._gpu_note = "Waiting for a GPU reading."
        self._extra_warnings: list[str] = []
        self._last_heavy = 0.0
        self._heavy_gen = 0
        self._drawn_heavy = -1
        self._prev_disk = None
        self._prev_disk_time = None
        self._sparklines: list[Sparkline] = []
        self._selected_exe = ""
        self._selected_pid: int | None = None
        self._boot = psutil.boot_time()
        uname = self.monitor.os_info
        self._host_line = (
            f"{uname.system} {uname.release}  ·  {psutil.cpu_count() or 1} CPUs  ·  "
            f"{format_bytes(psutil.virtual_memory().total)} RAM"
        )
        self.process_filter = "all"
        self.sort_col = "mem"
        self.sort_desc = True
        self._detail_pid = None
        self._detail_static = ""
        self._disk_key = None
        self._disk_rows = []
        self._core_bars = []
        self._alert_key = None

        self.fonts = {
            "title": ctk.CTkFont(family="Segoe UI", size=22, weight="bold"),
            "section": ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
            "value": ctk.CTkFont(family="Segoe UI", size=28, weight="bold"),
            "body": ctk.CTkFont(family="Segoe UI", size=13),
            "small": ctk.CTkFont(family="Segoe UI", size=11),
            "nav": ctk.CTkFont(family="Segoe UI", size=14),
            "mono": ctk.CTkFont(family="Consolas", size=12),
            "clock": ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
        }

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._build_sidebar()
        self._style_trees()
        self._build_main()
        self.show_page("overview")

        threading.Thread(target=self._loop, name="monitor-sampler", daemon=True).start()
        self.after(200, self._pump)
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _build_sidebar(self) -> None:
        self.sidebar = ctk.CTkFrame(self, width=232, fg_color=SIDEBAR, corner_radius=0)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)
        self.sidebar.grid_columnconfigure(0, weight=1)
        self.sidebar.grid_rowconfigure(9, weight=1)

        ctk.CTkFrame(self.sidebar, height=3, fg_color=ACCENT, corner_radius=0).grid(
            row=0, column=0, sticky="ew"
        )
        ctk.CTkLabel(self.sidebar, text="System Monitor", font=self.fonts["title"], text_color=TEXT).grid(
            row=1, column=0, sticky="w", padx=20, pady=(18, 0)
        )
        ctk.CTkLabel(self.sidebar, text="This computer", font=self.fonts["small"], text_color=MUTED).grid(
            row=2, column=0, sticky="w", padx=20, pady=(0, 16)
        )

        self.nav_buttons = {}
        for index, (page, _label) in enumerate(NAV):
            button = ctk.CTkButton(
                self.sidebar,
                text="",
                anchor="w",
                height=40,
                corner_radius=8,
                font=self.fonts["nav"],
                command=lambda name=page: self.show_page(name),
            )
            button.grid(row=3 + index, column=0, sticky="ew", padx=12, pady=3)
            self.nav_buttons[page] = button

        theme_box = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        theme_box.grid(row=10, column=0, sticky="ew", padx=16, pady=(0, 8))
        ctk.CTkLabel(theme_box, text="Appearance", font=self.fonts["small"], text_color=MUTED).pack(
            anchor="w", pady=(0, 6)
        )
        self.theme_buttons = ctk.CTkSegmentedButton(
            theme_box,
            values=["System", "Light", "Dark"],
            command=self._on_theme,
            font=self.fonts["small"],
        )
        self.theme_buttons.set("System")
        self.theme_buttons.pack(fill="x")

        slider_box = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        slider_box.grid(row=11, column=0, sticky="ew", padx=16, pady=(0, 18))
        self.interval_label = ctk.CTkLabel(
            slider_box, text="Refresh every 1.0s", font=self.fonts["small"], text_color=MUTED
        )
        self.interval_label.pack(anchor="w", pady=(0, 6))
        self.interval_slider = ctk.CTkSlider(
            slider_box, from_=0.5, to=5, number_of_steps=9, command=self._on_interval
        )
        self.interval_slider.set(1)
        self.interval_slider.pack(fill="x")

    def _build_main(self) -> None:
        self.main = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.main.grid(row=0, column=1, sticky="nsew")
        self.main.grid_columnconfigure(0, weight=1)
        self.main.grid_rowconfigure(1, weight=1)

        self.header = ctk.CTkFrame(self.main, fg_color=BG, corner_radius=0)
        self.header.grid(row=0, column=0, sticky="ew", padx=24, pady=(16, 6))
        self.header.grid_columnconfigure(0, weight=1)
        self.hostname = ctk.CTkLabel(
            self.header, text=self.monitor.os_info.node or "This PC", font=self.fonts["title"], text_color=TEXT
        )
        self.hostname.grid(row=0, column=0, sticky="w")
        self.subtitle = ctk.CTkLabel(
            self.header, text=self._host_line, font=self.fonts["small"], text_color=MUTED
        )
        self.subtitle.grid(row=1, column=0, sticky="w", pady=(2, 0))

        right = ctk.CTkFrame(self.header, fg_color="transparent")
        right.grid(row=0, column=1, rowspan=2, sticky="e")
        self.battery = ctk.CTkLabel(right, text="", font=self.fonts["small"], text_color=MUTED)
        self.pill = ctk.CTkButton(
            right,
            text="Starting",
            font=self.fonts["small"],
            text_color=TEXT,
            fg_color=CARD,
            hover_color=HOVER,
            corner_radius=12,
            height=28,
            command=lambda: self.show_page("alerts"),
        )
        self.clock = ctk.CTkLabel(right, text="", font=self.fonts["clock"], text_color=TEXT)
        self.pill.pack(side="left", padx=(0, 12))
        self.clock.pack(side="left")

        self.stack = ctk.CTkFrame(self.main, fg_color=BG, corner_radius=0)
        self.stack.grid(row=1, column=0, sticky="nsew")
        self.stack.grid_columnconfigure(0, weight=1)
        self.stack.grid_rowconfigure(0, weight=1)
        self.pages = {}
        self._build_overview()
        self._build_processes()
        self._build_network()
        self._build_investigate()
        self._build_alerts()
        self._build_memory()

        self.status = ctk.CTkFrame(self.main, fg_color=SIDEBAR, height=32, corner_radius=0)
        self.status.grid(row=2, column=0, sticky="ew")
        self.status.grid_columnconfigure(0, weight=1)
        self.status_label = ctk.CTkLabel(
            self.status, text="Waiting for the first sample", font=self.fonts["small"], text_color=MUTED
        )
        self.status_label.grid(row=0, column=0, sticky="w", padx=24, pady=6)
        self.status_error = ctk.CTkLabel(
            self.status, text="", font=self.fonts["small"], text_color=DANGER
        )
        self.status_error.grid(row=0, column=1, sticky="e", padx=24, pady=6)

    def _build_overview(self) -> None:
        page = ctk.CTkScrollableFrame(self.stack, fg_color=BG, corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        self.pages["overview"] = page

        cards = ctk.CTkFrame(page, fg_color="transparent")
        cards.pack(fill="x", padx=18, pady=(8, 12))
        for column in range(4):
            cards.grid_columnconfigure(column, weight=1)
        self.cpu_card = MetricCard(cards, "CPU", ACCENT, self.fonts)
        self.mem_card = MetricCard(cards, "MEMORY", PURPLE, self.fonts)
        self.disk_card = MetricCard(cards, "DISK", OK, self.fonts)
        self.swap_card = MetricCard(cards, "SWAP", WARN, self.fonts)
        for column, card in enumerate((self.cpu_card, self.mem_card, self.disk_card, self.swap_card)):
            card.grid(row=0, column=column, sticky="nsew", padx=6)

        charts = ctk.CTkFrame(page, fg_color="transparent")
        charts.pack(fill="x", padx=18, pady=(0, 12))
        charts.grid_columnconfigure((0, 1), weight=1)
        self.cpu_chart = self._chart_card(charts, "CPU  ·  recent samples", ACCENT, FILL_CPU, 100)
        self.mem_chart = self._chart_card(charts, "Memory  ·  recent samples", PURPLE, FILL_MEM, 100)
        self.cpu_chart.grid(row=0, column=0, sticky="nsew", padx=6)
        self.mem_chart.grid(row=0, column=1, sticky="nsew", padx=6)

        split = ctk.CTkFrame(page, fg_color="transparent")
        split.pack(fill="x", padx=18, pady=(0, 12))
        split.grid_columnconfigure((0, 1), weight=1)
        cores = ctk.CTkFrame(split, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        cores.grid(row=0, column=0, sticky="nsew", padx=6)
        ctk.CTkLabel(cores, text="Logical processors", font=self.fonts["section"], text_color=TEXT).pack(
            anchor="w", padx=16, pady=(14, 8)
        )
        self.core_host = ctk.CTkFrame(cores, fg_color="transparent")
        self.core_host.pack(fill="x", padx=16, pady=(0, 16))

        top = ctk.CTkFrame(split, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        top.grid(row=0, column=1, sticky="nsew", padx=6)
        ctk.CTkLabel(top, text="Highest memory", font=self.fonts["section"], text_color=TEXT).pack(
            anchor="w", padx=16, pady=(14, 8)
        )
        self.top_rows = []
        for _ in range(5):
            row = ctk.CTkFrame(top, fg_color="transparent")
            row.pack(fill="x", padx=16, pady=3)
            row.grid_columnconfigure(0, weight=1)
            name = ctk.CTkLabel(row, text=" ", font=self.fonts["body"], text_color=TEXT)
            name.grid(row=0, column=0, sticky="w")
            meta = ctk.CTkLabel(row, text="", font=self.fonts["small"], text_color=MUTED)
            meta.grid(row=0, column=1, sticky="e")
            bar = ctk.CTkProgressBar(row, height=5, progress_color=PURPLE, fg_color=TRACK)
            bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(3, 0))
            bar.set(0)
            self.top_rows.append((name, meta, bar))
        ctk.CTkFrame(top, height=8, fg_color="transparent").pack()

        self.alert_strip = ctk.CTkButton(
            page,
            text="Collecting the first sample",
            anchor="w",
            height=42,
            fg_color=CARD,
            hover_color=ACCENT_SOFT,
            text_color=MUTED,
            font=self.fonts["body"],
            command=lambda: self.show_page("alerts"),
        )
        self.alert_strip.pack(fill="x", padx=24, pady=(0, 12))

        disk_card = ctk.CTkFrame(page, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        disk_card.pack(fill="x", padx=24, pady=(0, 20))
        ctk.CTkLabel(disk_card, text="Volumes", font=self.fonts["section"], text_color=TEXT).pack(
            anchor="w", padx=16, pady=(14, 8)
        )
        self.disk_list = ctk.CTkFrame(disk_card, fg_color="transparent")
        self.disk_list.pack(fill="x", padx=16, pady=(0, 16))

    def _chart_card(self, master, title: str, color: str, fill: str, ymax: float | None, formatter=None):
        card = ctk.CTkFrame(master, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        ctk.CTkLabel(card, text=title, font=self.fonts["section"], text_color=TEXT).pack(
            anchor="w", padx=16, pady=(14, 4)
        )
        card.spark = Sparkline(card, color=color, fill=fill, ymax=ymax, formatter=formatter, height=150, bg=CARD)
        card.spark.pack(fill="x", padx=8, pady=(0, 10))
        self._sparklines.append(card.spark)
        return card

    def _build_processes(self) -> None:
        page = ctk.CTkFrame(self.stack, fg_color=BG, corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)
        self.pages["processes"] = page

        toolbar = ctk.CTkFrame(page, fg_color="transparent")
        toolbar.grid(row=0, column=0, sticky="ew", padx=24, pady=(8, 8))
        toolbar.grid_columnconfigure(0, weight=1)
        self.search_var = ctk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refresh_processes())
        ctk.CTkEntry(
            toolbar,
            textvariable=self.search_var,
            placeholder_text="Search name, user, or PID",
            placeholder_text_color=MUTED,
            height=36,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 12))
        self.process_count = ctk.CTkLabel(toolbar, text="", font=self.fonts["small"], text_color=MUTED)
        self.process_count.grid(row=0, column=1, sticky="e")
        self.filter_buttons = ctk.CTkSegmentedButton(
            toolbar,
            values=["All", "Hidden", "Elevated", "Network", "Rising"],
            command=self._on_filter,
            font=self.fonts["small"],
        )
        self.filter_buttons.set("All")
        self.filter_buttons.grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))

        table = ctk.CTkFrame(page, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        table.grid(row=1, column=0, sticky="nsew", padx=24, pady=(0, 8))
        table.grid_columnconfigure(0, weight=1)
        table.grid_rowconfigure(0, weight=1)
        columns = ("pid", "name", "user", "cpu", "mem", "disk", "net", "flags")
        self.process_tree = self._make_tree(table, columns)
        headings = {
            "pid": "PID",
            "name": "Name",
            "user": "User",
            "cpu": "CPU",
            "mem": "Memory",
            "disk": "Disk",
            "net": "Network",
            "flags": "Flags",
        }
        widths = {
            "pid": 70,
            "name": 220,
            "user": 160,
            "cpu": 70,
            "mem": 100,
            "disk": 90,
            "net": 100,
            "flags": 130,
        }
        for column in columns:
            self.process_tree.heading(column, text=headings[column], command=lambda name=column: self._sort_by(name))
            anchor = "e" if column in {"cpu", "mem", "disk", "net"} else "w"
            self.process_tree.column(column, width=widths[column], minwidth=60, anchor=anchor, stretch=column == "name")
        self.process_tree.tag_configure("hidden", foreground=pick(DANGER))
        self.process_tree.tag_configure("elevated", foreground=pick(WARN))
        self.process_tree.tag_configure("leak", foreground=pick(WARN))
        self.process_tree.tag_configure("new", foreground=pick(OK))
        scroll = ctk.CTkScrollbar(table, command=self.process_tree.yview)
        self.process_tree.configure(yscrollcommand=scroll.set)
        self.process_tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        scroll.grid(row=0, column=1, sticky="ns", padx=(0, 8), pady=8)
        self.process_tree.bind("<<TreeviewSelect>>", lambda _event: self._refresh_detail(refetch=True))
        self._attach_row_actions(self.process_tree, lambda iid: int(iid))

        actions = ctk.CTkFrame(page, fg_color="transparent")
        actions.grid(row=2, column=0, sticky="ew", padx=24, pady=(0, 4))
        self.end_task_btn = ctk.CTkButton(
            actions,
            text="End task",
            width=100,
            height=32,
            fg_color=DANGER,
            hover_color=WARN,
            command=self._end_selected_task,
        )
        self.end_task_btn.pack(side="left", padx=(0, 8))
        self.open_location_btn = ctk.CTkButton(
            actions, text="Open file location", width=150, height=32, command=self._open_process_location
        )
        self.open_location_btn.pack(side="left", padx=(0, 8))
        self.open_cwd_btn = ctk.CTkButton(
            actions, text="Open working folder", width=160, height=32, command=self._open_working_folder
        )
        self.open_cwd_btn.pack(side="left", padx=(0, 8))
        self.copy_path_btn = ctk.CTkButton(
            actions, text="Copy path", width=110, height=32, command=self._copy_process_path
        )
        self.copy_path_btn.pack(side="left", padx=(0, 8))
        self.admin_btn = ctk.CTkButton(
            actions,
            text="Restart as administrator",
            width=180,
            height=32,
            fg_color=WARN,
            hover_color=DANGER,
            command=self._relaunch_as_admin,
        )
        if not running_as_admin():
            self.admin_btn.pack(side="left")
        self._set_process_actions(False)
        self.action_note = ctk.CTkLabel(actions, text="", font=self.fonts["small"], text_color=MUTED)
        self.action_note.pack(side="right")

        self.detail = ctk.CTkLabel(
            page,
            text="Select a process. Right-click it for Efficiency mode, Search online, Properties, and a memory dump.",
            font=self.fonts["small"],
            text_color=MUTED,
            justify="left",
            anchor="w",
            wraplength=980,
        )
        self.detail.grid(row=3, column=0, sticky="ew", padx=28, pady=(0, 12))

    def _build_network(self) -> None:
        page = ctk.CTkScrollableFrame(self.stack, fg_color=BG, corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        self.pages["network"] = page

        rates = ctk.CTkFrame(page, fg_color="transparent")
        rates.pack(fill="x", padx=18, pady=(8, 12))
        rates.grid_columnconfigure((0, 1), weight=1)
        self.down_card = self._rate_card(rates, "DOWNLOAD", OK)
        self.up_card = self._rate_card(rates, "UPLOAD", ACCENT)
        self.down_card.grid(row=0, column=0, sticky="nsew", padx=6)
        self.up_card.grid(row=0, column=1, sticky="nsew", padx=6)

        charts = ctk.CTkFrame(page, fg_color="transparent")
        charts.pack(fill="x", padx=18, pady=(0, 12))
        charts.grid_columnconfigure((0, 1), weight=1)
        self.down_chart = self._chart_card(charts, "Download", OK, FILL_DOWN, None, format_rate)
        self.up_chart = self._chart_card(charts, "Upload", ACCENT, FILL_CPU, None, format_rate)
        self.down_chart.grid(row=0, column=0, sticky="nsew", padx=6)
        self.up_chart.grid(row=0, column=1, sticky="nsew", padx=6)

        self.conn_label = ctk.CTkLabel(page, text="", font=self.fonts["body"], text_color=MUTED, anchor="w")
        self.conn_label.pack(fill="x", padx=28, pady=(0, 8))

        traffic = ctk.CTkFrame(page, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        traffic.pack(fill="x", padx=24, pady=(0, 12))
        ctk.CTkLabel(traffic, text="Who is using the network", font=self.fonts["section"], text_color=TEXT).pack(
            anchor="w", padx=16, pady=(14, 4)
        )
        self.traffic_note = ctk.CTkLabel(
            traffic,
            text="Matching programs to their connections.",
            font=self.fonts["small"],
            text_color=MUTED,
            wraplength=900,
            justify="left",
        )
        self.traffic_note.pack(anchor="w", padx=16, pady=(0, 8))
        if not running_as_admin():
            ctk.CTkButton(
                traffic,
                text="Restart as administrator to measure bytes",
                width=280,
                height=32,
                fg_color=WARN,
                hover_color=DANGER,
                command=self._relaunch_as_admin,
            ).pack(anchor="w", padx=16, pady=(0, 8))
        self.traffic_tree = self._make_tree(
            traffic, ("name", "pid", "down", "up", "connections", "peers"), height=8
        )
        for column, heading, width in (
            ("name", "Program", 220),
            ("pid", "PID", 80),
            ("down", "Download", 120),
            ("up", "Upload", 120),
            ("connections", "Connections", 110),
            ("peers", "Talking to", 280),
        ):
            self.traffic_tree.heading(column, text=heading)
            self.traffic_tree.column(column, width=width, anchor="w", stretch=column in {"name", "peers"})
        self.traffic_tree.pack(fill="x", padx=8, pady=(0, 12))
        self._attach_row_actions(self.traffic_tree, lambda iid: int(iid[1:]))

        listeners = ctk.CTkFrame(page, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        listeners.pack(fill="x", padx=24, pady=(0, 12))
        ctk.CTkLabel(listeners, text="Listening TCP ports", font=self.fonts["section"], text_color=TEXT).pack(
            anchor="w", padx=16, pady=(14, 8)
        )
        self.listener_tree = self._make_tree(listeners, ("port", "name", "pid"), height=12)
        for column, heading, width in (("port", "Port", 90), ("name", "Program", 280), ("pid", "PID", 90)):
            self.listener_tree.heading(column, text=heading)
            self.listener_tree.column(column, width=width, anchor="w", stretch=column == "name")
        self.listener_tree.pack(fill="x", padx=8, pady=(0, 12))
        self._attach_row_actions(self.listener_tree, lambda iid: int(iid.rsplit("-", 1)[-1]))

        nic_card = ctk.CTkFrame(page, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        nic_card.pack(fill="x", padx=24, pady=(0, 20))
        ctk.CTkLabel(nic_card, text="Interfaces", font=self.fonts["section"], text_color=TEXT).pack(
            anchor="w", padx=16, pady=(14, 8)
        )
        columns = ("name", "status", "address", "down", "up", "received", "sent")
        self.nic_tree = self._make_tree(nic_card, columns, height=8)
        headings = {
            "name": "Interface",
            "status": "Status",
            "address": "Address",
            "down": "Download",
            "up": "Upload",
            "received": "Received",
            "sent": "Sent",
        }
        for column, heading in headings.items():
            self.nic_tree.heading(column, text=heading)
            self.nic_tree.column(column, width=120, anchor="w", stretch=column in {"name", "address"})
        self.nic_tree.tag_configure("down", foreground=pick(MUTED))
        self.nic_tree.pack(fill="x", padx=8, pady=(0, 12))

    def _rate_card(self, master, title: str, color: str) -> ctk.CTkFrame:
        card = ctk.CTkFrame(master, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        ctk.CTkLabel(card, text=title, text_color=MUTED, font=self.fonts["small"]).pack(
            anchor="w", padx=16, pady=(14, 0)
        )
        value = ctk.CTkLabel(card, text="—", text_color=color, font=self.fonts["value"])
        value.pack(anchor="w", padx=16, pady=(2, 0))
        total = ctk.CTkLabel(card, text=" ", text_color=MUTED, font=self.fonts["small"])
        total.pack(anchor="w", padx=16, pady=(0, 16))
        card.value = value
        card.total = total
        return card

    def _build_investigate(self) -> None:
        page = ctk.CTkScrollableFrame(self.stack, fg_color=BG, corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        self.pages["investigate"] = page
        ctk.CTkLabel(page, text="Investigate", font=self.fonts["section"], text_color=TEXT).pack(
            anchor="w", padx=28, pady=(12, 4)
        )
        ctk.CTkLabel(
            page,
            text=(
                "Looks for rising memory, a full file cache, dropped network buffers, "
                "a saturated disk queue, and GPU load. Rising memory is a leak candidate, not proof."
            ),
            font=self.fonts["small"],
            text_color=MUTED,
            wraplength=900,
            justify="left",
        ).pack(anchor="w", padx=28, pady=(0, 12))

        cards = ctk.CTkFrame(page, fg_color="transparent")
        cards.pack(fill="x", padx=18, pady=(0, 12))
        for column in range(4):
            cards.grid_columnconfigure(column, weight=1)
        self.cache_card = MetricCard(cards, "CACHE", ACCENT, self.fonts)
        self.buffer_card = MetricCard(cards, "BUFFERS", DANGER, self.fonts)
        self.queue_card = MetricCard(cards, "DISK QUEUE", WARN, self.fonts)
        self.gpu_card = MetricCard(cards, "GPU", PURPLE, self.fonts)
        for column, card in enumerate((self.cache_card, self.buffer_card, self.queue_card, self.gpu_card)):
            card.grid(row=0, column=column, sticky="nsew", padx=6)

        self.finding_host = ctk.CTkFrame(page, fg_color="transparent")
        self.finding_host.pack(fill="x", padx=24, pady=(0, 12))
        self._finding_key = None

        leak_card = ctk.CTkFrame(page, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        leak_card.pack(fill="x", padx=24, pady=(0, 20))
        ctk.CTkLabel(leak_card, text="Memory still climbing", font=self.fonts["section"], text_color=TEXT).pack(
            anchor="w", padx=16, pady=(14, 4)
        )
        self.leak_summary = ctk.CTkLabel(
            leak_card,
            text="Needs a few samples before a climb can be judged.",
            font=self.fonts["small"],
            text_color=MUTED,
        )
        self.leak_summary.pack(anchor="w", padx=16, pady=(0, 8))
        self.leak_tree = self._make_tree(leak_card, ("pid", "name", "growth", "handles", "note"), height=8)
        for column, heading, width in (
            ("pid", "PID", 80),
            ("name", "Name", 220),
            ("growth", "Growth", 120),
            ("handles", "Handles", 140),
            ("note", "Note", 220),
        ):
            self.leak_tree.heading(column, text=heading)
            self.leak_tree.column(column, width=width, anchor="w", stretch=column == "name")
        self.leak_tree.tag_configure("leak", foreground=pick(WARN))
        self.leak_tree.pack(fill="x", padx=8, pady=(0, 12))

    def _build_alerts(self) -> None:
        page = ctk.CTkScrollableFrame(self.stack, fg_color=BG, corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        self.pages["alerts"] = page
        ctk.CTkLabel(page, text="Threshold alerts", font=self.fonts["section"], text_color=TEXT).pack(
            anchor="w", padx=28, pady=(12, 4)
        )
        ctk.CTkLabel(
            page,
            text="Same limits as the terminal monitor: CPU 85%, memory 90%, disk 90%, swap 80%.",
            font=self.fonts["small"],
            text_color=MUTED,
        ).pack(anchor="w", padx=28, pady=(0, 12))
        self.alert_host = ctk.CTkFrame(page, fg_color="transparent")
        self.alert_host.pack(fill="x", padx=24, pady=(0, 12))

    def _build_memory(self) -> None:
        page = ctk.CTkFrame(self.stack, fg_color=BG, corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(2, weight=1)
        self.pages["memory"] = page

        intro = ctk.CTkFrame(page, fg_color="transparent")
        intro.grid(row=0, column=0, sticky="ew", padx=24, pady=(8, 8))
        ctk.CTkLabel(intro, text="Memory", font=self.fonts["section"], text_color=TEXT).pack(anchor="w")
        self.memory_summary = ctk.CTkLabel(
            intro,
            text="Processes above 500 MB are marked for review. High use is not proof of a leak.",
            font=self.fonts["small"],
            text_color=MUTED,
        )
        self.memory_summary.pack(anchor="w", pady=(2, 0))
        ctk.CTkLabel(
            intro,
            text="Double-click a row to open it. Right-click for End task and the other Task Manager actions.",
            font=self.fonts["small"],
            text_color=MUTED,
        ).pack(anchor="w")

        bars = ctk.CTkFrame(page, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        bars.grid(row=1, column=0, sticky="ew", padx=24, pady=(0, 8))
        self.ram_label = ctk.CTkLabel(bars, text="RAM", font=self.fonts["body"], text_color=TEXT)
        self.ram_label.pack(anchor="w", padx=16, pady=(14, 4))
        self.ram_bar = ctk.CTkProgressBar(bars, height=10, progress_color=PURPLE, fg_color=TRACK)
        self.ram_bar.pack(fill="x", padx=16)
        self.ram_bar.set(0)
        self.swap_label = ctk.CTkLabel(bars, text="Swap", font=self.fonts["body"], text_color=TEXT)
        self.swap_label.pack(anchor="w", padx=16, pady=(12, 4))
        self.swap_bar = ctk.CTkProgressBar(bars, height=10, progress_color=WARN, fg_color=TRACK)
        self.swap_bar.pack(fill="x", padx=16, pady=(0, 16))
        self.swap_bar.set(0)

        table = ctk.CTkFrame(page, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        table.grid(row=2, column=0, sticky="nsew", padx=24, pady=(0, 16))
        table.grid_columnconfigure(0, weight=1)
        table.grid_rowconfigure(0, weight=1)
        self.memory_tree = self._make_tree(table, ("pid", "name", "mem", "share", "note"))
        for column, heading, width in (
            ("pid", "PID", 80),
            ("name", "Name", 260),
            ("mem", "Resident", 120),
            ("share", "Share of RAM", 120),
            ("note", "Note", 160),
        ):
            self.memory_tree.heading(column, text=heading)
            self.memory_tree.column(column, width=width, anchor="w", stretch=column == "name")
        self.memory_tree.tag_configure("heavy", foreground=pick(WARN))
        scroll = ctk.CTkScrollbar(table, command=self.memory_tree.yview)
        self.memory_tree.configure(yscrollcommand=scroll.set)
        self.memory_tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        scroll.grid(row=0, column=1, sticky="ns", padx=(0, 8), pady=8)
        self._attach_row_actions(self.memory_tree, lambda iid: int(iid[1:]))

    def _make_tree(self, parent, columns, height: int | None = None) -> ttk.Treeview:
        kwargs = {"columns": columns, "show": "headings", "style": "Monitor.Treeview", "selectmode": "browse"}
        if height is not None:
            kwargs["height"] = height
        return ttk.Treeview(parent, **kwargs)

    def _style_trees(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Monitor.Treeview",
            background=pick(CARD),
            foreground=pick(TEXT),
            fieldbackground=pick(CARD),
            borderwidth=0,
            bordercolor=pick(CARD),
            lightcolor=pick(CARD),
            darkcolor=pick(CARD),
            rowheight=32,
            font=("Segoe UI", 11),
        )
        style.configure(
            "Monitor.Treeview.Heading",
            background=pick(SIDEBAR),
            foreground=pick(MUTED),
            relief="flat",
            borderwidth=0,
            font=("Segoe UI", 10),
        )
        style.map(
            "Monitor.Treeview",
            background=[("selected", pick(ACCENT_SOFT))],
            foreground=[("selected", pick(SELECTED_TEXT))],
        )
        style.map("Monitor.Treeview.Heading", background=[("active", pick(HOVER))])
        style.layout("Monitor.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])

    def show_page(self, page: str) -> None:
        self.page = page
        for name, frame in self.pages.items():
            if name == page:
                frame.grid(row=0, column=0, sticky="nsew")
            else:
                frame.grid_remove()
        self._render_nav()
        if self._snapshot is not None:
            self._apply(self._snapshot, record_history=False)

    def _render_nav(self) -> None:
        count = len(self._warnings)
        for page, label in NAV:
            text = f"Alert" if page == "alerts" and count == 1 else (
                f"Alerts ({count})" if page == "alerts" and count else label
            )
            active = page == self.page
            self.nav_buttons[page].configure(
                text=f"   {text}",
                fg_color=ACCENT_SOFT if active else "transparent",
                text_color=TEXT if active else MUTED,
                hover_color=ACCENT_SOFT,
            )

    def _on_theme(self, value: str) -> None:
        ctk.set_appearance_mode({"System": "system", "Light": "light", "Dark": "dark"}[value])
        if hasattr(self, "process_tree"):
            self.after(20, self._restyle_native)

    def _restyle_native(self) -> None:
        self._style_trees()
        self.process_tree.tag_configure("hidden", foreground=pick(DANGER))
        self.process_tree.tag_configure("elevated", foreground=pick(WARN))
        self.process_tree.tag_configure("leak", foreground=pick(WARN))
        self.process_tree.tag_configure("new", foreground=pick(OK))
        self.nic_tree.tag_configure("down", foreground=pick(MUTED))
        self.memory_tree.tag_configure("heavy", foreground=pick(WARN))
        if hasattr(self, "leak_tree"):
            self.leak_tree.tag_configure("leak", foreground=pick(WARN))
        for spark in self._sparklines:
            spark.apply_theme()

    def _set_process_actions(self, has_process: bool) -> None:
        path = self._selected_exe if has_process else ""
        can_open = bool(path and os.path.isfile(path))
        self.open_location_btn.configure(state="normal" if can_open else "disabled")
        self.copy_path_btn.configure(state="normal" if path else "disabled")
        self.open_cwd_btn.configure(state="normal" if has_process else "disabled")
        self.end_task_btn.configure(state="normal" if has_process else "disabled")

    def _relaunch_as_admin(self) -> None:
        if relaunch_elevated():
            self.after(300, self._close)
        else:
            self.action_note.configure(text="The system did not start an elevated window.")

    def _open_process_location(self) -> None:
        pid = self._selected_process_pid()
        if pid is None:
            return
        self._open_location_for(pid)

    def _open_working_folder(self) -> None:
        pid = self._selected_pid
        if pid is None:
            return
        row = self._row_by_pid.get(pid, {})
        name = row.get("name") or str(pid)
        if is_windows_component(name, pid):
            self._tell(f"{name} is part of Windows. It has no folder. Task Manager cannot open one either.")
            return
        try:
            folder = psutil.Process(pid).cwd()
        except (psutil.Error, OSError):
            self._tell("This program does not share its working folder.")
            return
        message = reveal_path(folder)
        self._tell(message or "Opened the working folder.")

    def _copy_process_path(self) -> None:
        if not self._selected_exe:
            self.action_note.configure(text="There is no file path to copy.")
            return
        self.clipboard_clear()
        self.clipboard_append(self._selected_exe)
        self._tell("Path copied.")

    def _tell(self, text: str) -> None:
        if hasattr(self, "action_note"):
            self.action_note.configure(text=text)
        self.status_label.configure(text=text)

    def _selected_process_pid(self) -> int | None:
        if self._selected_pid is not None:
            return self._selected_pid
        selected = self.process_tree.selection()
        if not selected:
            return None
        try:
            return int(selected[0])
        except ValueError:
            return None

    def _end_selected_task(self) -> None:
        pid = self._selected_process_pid()
        if pid is None:
            self._tell("Select a process first.")
            return
        self._end_task(pid)

    def _end_task(self, pid: int) -> None:
        row = self._row_by_pid.get(pid, {})
        name = row.get("name") or str(pid)
        if is_windows_component(name, pid):
            self._tell(f"{name} is part of Windows. Ending it would stop the computer.")
            return
        if pid == os.getpid():
            self._tell("This window is System Monitor. Close it instead of ending the task.")
            return
        if not messagebox.askyesno("End task", f"End {name} (PID {pid})?", parent=self):
            return
        try:
            psutil.Process(pid).terminate()
        except psutil.NoSuchProcess:
            self._tell(f"{name} has already exited.")
            return
        except (psutil.AccessDenied, psutil.Error):
            self._tell(f"Windows refused to end {name}. Restart as administrator and try again.")
            return
        self._tell(f"Asked {name} to close.")

    def _search_online(self, pid: int) -> None:
        row = self._row_by_pid.get(pid, {})
        name = row.get("name") or str(pid)
        webbrowser.open(f"https://www.google.com/search?q={quote(name + ' windows process')}")
        self._tell(f"Searching the web for {name}.")

    def _toggle_efficiency(self, pid: int) -> None:
        row = self._row_by_pid.get(pid, {})
        name = row.get("name") or str(pid)
        if is_windows_component(name, pid):
            self._tell(f"{name} is part of Windows and cannot use Efficiency mode.")
            return
        enabled = pid not in self._efficient
        message = set_efficiency_mode(pid, enabled)
        if message:
            self._tell(message)
            return
        if enabled:
            self._efficient.add(pid)
            self._tell(f"Efficiency mode is on for {name}.")
        else:
            self._efficient.discard(pid)
            self._tell(f"Efficiency mode is off for {name}.")

    def _show_properties(self, pid: int) -> None:
        row = self._row_by_pid.get(pid, {})
        path = row.get("exe") or image_path(pid)
        message = show_file_properties(path)
        self._tell(message or "Opened Properties.")

    def _create_dump(self, pid: int) -> None:
        row = self._row_by_pid.get(pid, {})
        name = row.get("name") or "process"
        if is_windows_component(name, pid):
            self._tell(f"{name} is part of Windows and does not have a memory dump here.")
            return
        target = filedialog.asksaveasfilename(
            parent=self,
            title="Create memory dump file",
            initialfile=f"{name}-{pid}.dmp",
            defaultextension=".dmp",
            filetypes=[("Dump files", "*.dmp"), ("All files", "*.*")],
        )
        if not target:
            return
        message = write_minidump(pid, target)
        self._tell(message or f"Saved the dump to {target}")

    def _attach_row_actions(self, tree: ttk.Treeview, pid_of) -> None:
        def pid_at(event) -> int | None:
            iid = tree.identify_row(event.y)
            if not iid:
                return None
            tree.selection_set(iid)
            tree.focus(iid)
            try:
                return int(pid_of(iid))
            except (TypeError, ValueError):
                return None

        def open_row(event) -> None:
            pid = pid_at(event)
            if pid is not None and tree is not self.process_tree:
                self._open_process(pid)

        def popup(event) -> None:
            pid = pid_at(event)
            if pid is None:
                return
            row = self._row_by_pid.get(pid, {})
            name = row.get("name") or str(pid)
            menu = tk.Menu(self, tearoff=0)
            menu.add_command(label="End task", command=lambda: self._end_task(pid))
            label = "Efficiency mode off" if pid in self._efficient else "Efficiency mode"
            menu.add_command(label=label, command=lambda: self._toggle_efficiency(pid))
            menu.add_separator()
            menu.add_command(label="Go to details", command=lambda: self._open_process(pid))
            menu.add_command(label="Open file location", command=lambda: self._open_location_for(pid))
            menu.add_command(label="Search online", command=lambda: self._search_online(pid))
            menu.add_command(label="Properties", command=lambda: self._show_properties(pid))
            menu.add_command(label="Create memory dump file", command=lambda: self._create_dump(pid))
            menu.add_separator()
            menu.add_command(label=name, state="disabled")
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()

        tree.bind("<Double-1>", open_row)
        tree.bind("<Button-3>", popup)

    def _open_location_for(self, pid: int) -> None:
        row = self._row_by_pid.get(pid, {})
        name = row.get("name") or str(pid)
        if is_windows_component(name, pid):
            self._tell(f"{name} is part of Windows. It has no file to open, same as Task Manager.")
            return
        path = row.get("exe") or ""
        if not (path and os.path.isabs(path) and os.path.isfile(path)):
            path = image_path(pid)
        message = reveal_path(path)
        self._tell(message or "Opened the file location.")

    def _on_interval(self, value: float) -> None:
        self.interval = max(0.5, float(value))
        self.interval_label.configure(text=f"Refresh every {self.interval:.1f}s")

    def _on_filter(self, value: str) -> None:
        self.process_filter = value.lower()
        self._refresh_processes()

    def _sort_by(self, column: str) -> None:
        if self.sort_col == column:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_col = column
            self.sort_desc = column in {"cpu", "mem", "disk", "net", "pid"}
        headings = {
            "pid": "PID",
            "name": "Name",
            "user": "User",
            "cpu": "CPU",
            "mem": "Memory",
            "disk": "Disk",
            "net": "Network",
            "flags": "Flags",
        }
        arrow = "  ↓" if self.sort_desc else "  ↑"
        for name, label in headings.items():
            suffix = arrow if name == self.sort_col else ""
            self.process_tree.heading(name, text=label + suffix, command=lambda col=name: self._sort_by(col))
        self._refresh_processes()

    def _close(self) -> None:
        self._stop.set()
        self.destroy()

    def _loop(self) -> None:
        try:
            psutil.cpu_percent(interval=None, percpu=True)
        except Exception:
            pass
        self._stop.wait(0.4)
        while not self._stop.is_set():
            started = time.perf_counter()
            error = ""
            snapshot = None
            try:
                snapshot = self._collect()
                snapshot.update(self._heavy)
                self._publish(snapshot, error)
                if time.time() - self._last_heavy >= 3 or not self._heavy["processes"]:
                    self._heavy = self._sample_heavy()
                    self._last_heavy = time.time()
                    self._heavy_gen += 1
                    refreshed = dict(snapshot)
                    refreshed["ts"] = time.time()
                    refreshed["heavy_gen"] = self._heavy_gen
                    refreshed.update(self._heavy)
                    snapshot = refreshed
            except Exception as exc:
                error = str(exc)
            self._publish(snapshot, error)
            remaining = self.interval - (time.perf_counter() - started)
            if remaining > 0:
                self._stop.wait(remaining)

    def _publish(self, snapshot, error: str) -> None:
        with self._lock:
            if snapshot is not None:
                self._snapshot = snapshot
            self._error = error

    def _collect(self) -> dict:
        now = time.time()
        percpu = psutil.cpu_percent(interval=None, percpu=True) or [0.0]
        cpu = sum(percpu) / len(percpu)
        memory = psutil.virtual_memory()
        swap = psutil.swap_memory()
        try:
            root_disk = psutil.disk_usage(self.monitor.root_dir)
            root_percent = root_disk.percent
        except Exception:
            root_disk = None
            root_percent = "N/A"

        disks = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in (part.opts or "") or not part.fstype:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except Exception:
                continue
            disks.append(
                {
                    "mount": part.mountpoint,
                    "fstype": part.fstype,
                    "percent": usage.percent,
                    "used": usage.used,
                    "total": usage.total,
                    "free": usage.free,
                }
            )

        battery = None
        try:
            probe = psutil.sensors_battery()
        except Exception:
            probe = None
        if probe is not None and probe.percent is not None:
            battery = {"percent": probe.percent, "plugged": bool(probe.power_plugged)}

        health = {
            "CPU Usage (%)": cpu,
            "Memory Usage (%)": memory.percent,
            "Available Memory (MB)": round(memory.available / (1024 * 1024), 2),
            "Disk Usage (%)": root_percent,
            "Swap Usage (%)": swap.percent,
            "Total Swap (MB)": round(swap.total / (1024 * 1024), 2),
            "Used Swap (MB)": round(swap.used / (1024 * 1024), 2),
        }
        warnings = list(self.monitor.get_warnings(health))
        warnings.extend(self._extra_warnings)
        root = self.monitor.root_dir
        for disk in disks:
            if disk["mount"] != root and disk["percent"] > 90:
                warnings.append(f"High disk usage on {disk['mount']} ({disk['percent']:.0f}%).")

        pressure = self._sample_pressure(now, memory)
        network = self._sample_net(now)
        pressure["drop_rate"] = network["drop_rate"]
        pressure["error_rate"] = network["error_rate"]
        if pressure["disk_busy"] is not None and pressure["disk_busy"] >= 90:
            warnings.append(f"Disk queue is busy {pressure['disk_busy']:.0f}% of the time.")
        if pressure["drop_rate"] >= 1:
            warnings.append(f"Network buffers are dropping {pressure['drop_rate']:.1f} packets each second.")
        elif pressure["error_rate"] >= 1:
            warnings.append(f"Network interfaces are reporting {pressure['error_rate']:.1f} errors each second.")

        return {
            "ts": now,
            "cpu": cpu,
            "percpu": percpu,
            "memory": memory,
            "swap": swap,
            "root_disk": root_disk,
            "disks": disks,
            "battery": battery,
            "warnings": warnings,
            "heavy_gen": self._heavy_gen,
            "pressure": pressure,
            "gpus": list(self._gpus),
            "gpu_note": self._gpu_note,
            **network,
        }

    def _sample_net(self, now: float) -> dict:
        totals = psutil.net_io_counters()
        if self._prev_net is None or self._prev_net_time is None:
            down = up = 0.0
            drop_rate = error_rate = 0.0
        else:
            elapsed = max(now - self._prev_net_time, 1e-6)
            down = max(0.0, (totals.bytes_recv - self._prev_net.bytes_recv) / elapsed)
            up = max(0.0, (totals.bytes_sent - self._prev_net.bytes_sent) / elapsed)
            drops = (getattr(totals, "dropin", 0) + getattr(totals, "dropout", 0)) - (
                getattr(self._prev_net, "dropin", 0) + getattr(self._prev_net, "dropout", 0)
            )
            errors = (getattr(totals, "errin", 0) + getattr(totals, "errout", 0)) - (
                getattr(self._prev_net, "errin", 0) + getattr(self._prev_net, "errout", 0)
            )
            drop_rate = max(0.0, drops) / elapsed
            error_rate = max(0.0, errors) / elapsed
        self._prev_net = totals
        self._prev_net_time = now

        pernic = psutil.net_io_counters(pernic=True)
        stats = psutil.net_if_stats()
        addresses = psutil.net_if_addrs()
        elapsed = None if self._prev_nic_time is None else max(now - self._prev_nic_time, 1e-6)
        interfaces = []
        previous = {}
        for name, counters in pernic.items():
            prior = self._prev_nic.get(name)
            if prior is not None and elapsed:
                nic_down = max(0.0, (counters.bytes_recv - prior.bytes_recv) / elapsed)
                nic_up = max(0.0, (counters.bytes_sent - prior.bytes_sent) / elapsed)
            else:
                nic_down = nic_up = 0.0
            previous[name] = counters
            info = stats.get(name)
            ipv4 = ipv6 = ""
            for address in addresses.get(name, []):
                if address.family == socket.AF_INET and not ipv4:
                    ipv4 = address.address
                elif address.family == socket.AF_INET6 and not ipv6:
                    ipv6 = address.address.split("%")[0]
            interfaces.append(
                {
                    "name": name,
                    "up": bool(info.isup) if info else False,
                    "address": ipv4 or ipv6 or "—",
                    "down": nic_down,
                    "up_rate": nic_up,
                    "received": counters.bytes_recv,
                    "sent": counters.bytes_sent,
                }
            )
        self._prev_nic = previous
        self._prev_nic_time = now
        interfaces.sort(key=lambda item: (not item["up"], item["name"].lower()))
        return {
            "down": down,
            "up": up,
            "received": totals.bytes_recv,
            "sent": totals.bytes_sent,
            "interfaces": interfaces,
            "drop_rate": drop_rate,
            "error_rate": error_rate,
        }

    def _sample_pressure(self, now: float, memory) -> dict:
        cached, cache_note = cache_bytes(memory)
        disk_busy = None
        try:
            counters = psutil.disk_io_counters()
        except Exception:
            counters = None
        if counters is not None and hasattr(counters, "read_time") and self._prev_disk is not None and self._prev_disk_time is not None:
            elapsed = max(now - self._prev_disk_time, 1e-6)
            busy_ms = (counters.read_time - self._prev_disk.read_time) + (
                counters.write_time - self._prev_disk.write_time
            )
            disk_busy = max(0.0, min(100.0, (busy_ms / elapsed) / 10.0))
        if counters is not None:
            self._prev_disk = counters
            self._prev_disk_time = now
        return {
            "cache_bytes": cached,
            "cache_note": cache_note,
            "disk_busy": disk_busy,
            "drop_rate": 0.0,
            "error_rate": 0.0,
        }

    def _sample_heavy(self) -> dict:
        limited = False
        try:
            connections = psutil.net_connections(kind="inet")
        except (psutil.AccessDenied, PermissionError, OSError):
            connections = []
            limited = True
        except Exception:
            connections = []
            limited = True

        net_pids = {conn.pid for conn in connections if conn.pid}
        established = 0
        listeners = []
        seen = set()
        for conn in connections:
            if conn.status == psutil.CONN_ESTABLISHED:
                established += 1
            if conn.status != psutil.CONN_LISTEN or not conn.laddr or conn.pid is None:
                continue
            key = (conn.laddr.port, conn.pid)
            if key in seen:
                continue
            seen.add(key)
            listeners.append({"port": conn.laddr.port, "pid": conn.pid})
        listeners.sort(key=lambda item: (item["port"], item["pid"]))

        processes = []
        names = {}
        alive: dict[int, psutil.Process] = {}
        for proc in psutil.process_iter(attrs=PROCESS_ATTRS):
            info = proc.info
            pid = info.get("pid")
            if not pid:
                continue
            name = info.get("name") or "—"
            names[pid] = name
            exe = info.get("exe") or ""
            try:
                hidden = bool(exe) and os.path.isabs(exe) and not os.path.exists(exe)
            except OSError:
                hidden = False
            user = info.get("username") or ""
            elevated = user.lower() in ELEVATED_USERS or name == "vulnerable_process"
            memory_info = info.get("memory_info")
            rss = memory_info.rss if memory_info else 0
            cached = self._proc_cache.get(pid)
            cpu = 0.0
            if cached is not None:
                try:
                    cpu = float(cached.cpu_percent(interval=None) or 0.0)
                    alive[pid] = cached
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    cached = None
            if cached is None:
                try:
                    proc.cpu_percent(interval=None)
                except (psutil.Error, OSError):
                    pass
                alive[pid] = proc
            processes.append(
                {
                    "pid": pid,
                    "name": name,
                    "user": user or "—",
                    "cpu": cpu,
                    "mem": int(rss),
                    "hidden": hidden,
                    "elevated": elevated,
                    "network": pid in net_pids,
                    "exe": exe,
                    "search": f"{pid} {name} {user} {exe}".lower(),
                    "growth": 0,
                    "leak": False,
                    "handles": None,
                    "handle_growth": None,
                    "disk": None,
                    "net": None,
                    "conns": 0,
                }
            )
        self._proc_cache = alive
        self._annotate_growth(processes, alive)
        self._annotate_disk(processes, alive)
        self._gpus, note = query_gpus()
        self._gpu_note = note or f"{len(self._gpus)} GPU{'s' if len(self._gpus) != 1 else ''}"
        self._extra_warnings = self._diagnosis_warnings(processes)
        try:
            traffic, traffic_limited = self._sample_traffic(names)
        except Exception:
            traffic, traffic_limited = [], not running_as_admin()
        by_pid = {item["pid"]: item for item in traffic}
        for row in processes:
            item = by_pid.get(row["pid"])
            if not item:
                continue
            row["conns"] = item["connections"]
            if item.get("down") is not None:
                row["net"] = (item["down"] or 0) + (item["up"] or 0)

        for item in listeners:
            item["name"] = names.get(item["pid"], "—")

        return {
            "processes": processes,
            "listeners": listeners,
            "established": established,
            "listening": len(listeners),
            "connections_limited": limited,
            "gpus": list(self._gpus),
            "gpu_note": self._gpu_note,
            "traffic": traffic,
            "traffic_limited": traffic_limited,
        }

    def _sample_traffic(self, names: dict[int, str]) -> tuple[list[dict], bool]:
        usage, limited = tcp_usage()
        now = time.time()
        previous = self._traffic_prev
        elapsed = None if self._traffic_prev_time is None else max(now - self._traffic_prev_time, 1e-6)
        rows = []
        current: dict[int, tuple[int, int]] = {}
        for pid, item in usage.items():
            recv = int(item["recv"])
            sent = int(item["sent"])
            measured = int(item["measured"])
            current[pid] = (recv, sent)
            down = up = None
            if measured and elapsed and pid in previous:
                down = max(0.0, (recv - previous[pid][0]) / elapsed)
                up = max(0.0, (sent - previous[pid][1]) / elapsed)
            name = names.get(pid)
            if not name:
                try:
                    name = psutil.Process(pid).name()
                except (psutil.Error, OSError):
                    name = "—"
            rows.append(
                {
                    "pid": pid,
                    "name": name,
                    "down": down,
                    "up": up,
                    "connections": item["connections"],
                    "peers": ", ".join(item["peers"]) or "—",
                    "measured": measured,
                }
            )
        self._traffic_prev = current
        self._traffic_prev_time = now
        rows.sort(
            key=lambda row: (
                -((row["down"] or 0) + (row["up"] or 0)),
                -row["connections"],
                row["name"].lower(),
            )
        )
        return rows[:40], limited

    def _annotate_growth(self, processes: list[dict], alive: dict[int, psutil.Process]) -> None:
        pids = set()
        for row in processes:
            pid = row["pid"]
            pids.add(pid)
            history = self._rss_track.setdefault(pid, deque(maxlen=12))
            history.append(row["mem"])
            row["growth"] = history[-1] - history[0]
            row["leak"] = looks_like_leak(history)
        for row in sorted(processes, key=lambda item: item["mem"], reverse=True)[:30]:
            proc = alive.get(row["pid"])
            if proc is None:
                continue
            count = handle_count(proc)
            if count is None:
                continue
            history = self._handle_track.setdefault(row["pid"], deque(maxlen=12))
            history.append(count)
            row["handles"] = count
            row["handle_growth"] = count - history[0]
        self._rss_track = {pid: history for pid, history in self._rss_track.items() if pid in pids}
        self._handle_track = {pid: history for pid, history in self._handle_track.items() if pid in pids}

    def _annotate_disk(self, processes: list[dict], alive: dict[int, psutil.Process]) -> None:
        now = time.time()
        elapsed = None if self._io_prev_time is None else max(now - self._io_prev_time, 1e-6)
        current: dict[int, int] = {}
        for row in processes:
            proc = alive.get(row["pid"])
            if proc is None:
                continue
            try:
                counters = proc.io_counters()
                total = int(counters.read_bytes + counters.write_bytes)
            except (psutil.Error, OSError, AttributeError):
                continue
            current[row["pid"]] = total
            previous = self._io_prev.get(row["pid"])
            if previous is not None and elapsed:
                row["disk"] = max(0.0, (total - previous) / elapsed)
        self._io_prev = current
        self._io_prev_time = now

    def _diagnosis_warnings(self, processes: list[dict]) -> list[str]:
        notes = []
        leaks = [row for row in processes if row.get("leak")]
        if leaks:
            names = ", ".join(row["name"] for row in leaks[:3])
            word = "process" if len(leaks) == 1 else "processes"
            notes.append(f"{len(leaks)} {word} keep gaining memory: {names}.")
        growing_handles = [row for row in processes if (row.get("handle_growth") or 0) >= 250]
        if growing_handles:
            names = ", ".join(row["name"] for row in growing_handles[:3])
            word = "process" if len(growing_handles) == 1 else "processes"
            notes.append(f"{len(growing_handles)} {word} are opening handles faster than they close them: {names}.")
        for gpu in self._gpus:
            if gpu["util"] is not None and gpu["util"] >= 95:
                notes.append(f"{gpu['name']} is at {gpu['util']:.0f}% GPU use.")
            total = gpu["mem_total"] or 0
            if total and gpu["mem_used"] / total >= 0.9:
                notes.append(f"{gpu['name']} video memory is nearly full.")
        return notes

    def _pump(self) -> None:
        self.clock.configure(text=datetime.now().strftime("%H:%M:%S"))
        with self._lock:
            snapshot = self._snapshot
            error = self._error
        self.status_error.configure(text=error)
        if snapshot is not None and snapshot["ts"] != self._seen_ts:
            self._seen_ts = snapshot["ts"]
            try:
                self._apply(snapshot, record_history=True)
            except Exception as exc:
                self.status_error.configure(text=str(exc))
        self.after(200, self._pump)

    def _apply(self, snapshot: dict, record_history: bool) -> None:
        if record_history and snapshot["ts"] != self._hist_ts:
            self._hist_cpu.append(snapshot["cpu"])
            self._hist_mem.append(snapshot["memory"].percent)
            self._hist_down.append(snapshot["down"])
            self._hist_up.append(snapshot["up"])
            self._hist_ts = snapshot["ts"]
            self._track_new(snapshot["processes"])

        self._snapshot = snapshot
        self._processes = snapshot["processes"]
        self._row_by_pid = {row["pid"]: row for row in self._processes}
        self._warnings = snapshot["warnings"]
        self._update_header(snapshot)
        self._update_status(snapshot)
        self._render_nav()

        if self.page == "overview":
            self._update_overview(snapshot)
        elif self.page == "processes" and snapshot.get("heavy_gen") != self._drawn_heavy:
            self._drawn_heavy = snapshot["heavy_gen"]
            self._refresh_processes()
        elif self.page == "network":
            self._update_network(snapshot)
        elif self.page == "investigate":
            self._update_investigate(snapshot)
        elif self.page == "alerts":
            self._update_alerts(snapshot)
        elif self.page == "memory":
            self._update_memory(snapshot)

    def _track_new(self, processes: list[dict]) -> None:
        pids = {row["pid"] for row in processes}
        now = time.time()
        if self._seen_pids is None:
            if pids:
                self._seen_pids = pids
            return
        for pid in pids - self._seen_pids:
            self._new_until[pid] = now + 8
        self._seen_pids = pids
        self._new_until = {
            pid: expiry for pid, expiry in self._new_until.items() if expiry > now and pid in pids
        }

    def _update_header(self, snapshot: dict) -> None:
        uptime = format_duration(time.time() - self._boot)
        self.subtitle.configure(text=f"{self._host_line}  ·  up {uptime}")
        n = len(snapshot["warnings"])
        if n == 1:
            pill = "  1 alert  "
        elif n:
            pill = f"  {n} alerts  "
        else:
            pill = ""
        if n:
            self.pill.configure(text=pill, fg_color=DANGER_SOFT, text_color=DANGER)
        else:
            self.pill.configure(text="  Healthy  ", fg_color=OK_SOFT, text_color=OK)
        battery = snapshot.get("battery")
        if battery:
            state = "Charging" if battery["plugged"] else "On battery"
            self.battery.configure(text=f"{battery['percent']:.0f}%  ·  {state}")
            if not self.battery.winfo_ismapped():
                self.battery.pack(side="left", padx=(0, 10), before=self.pill)
        elif self.battery.winfo_ismapped():
            self.battery.pack_forget()

    def _update_status(self, snapshot: dict) -> None:
        stamp = datetime.fromtimestamp(snapshot["ts"]).strftime("%H:%M:%S")
        heavy = sum(1 for row in snapshot["processes"] if row["mem"] >= HEAVY_BYTES)
        self.status_label.configure(
            text=(
                f"Updated {stamp}   ·   {len(snapshot['processes'])} processes   ·   "
                f"{heavy} above 500 MB   ·   this computer only"
            )
        )

    def _update_overview(self, snapshot: dict) -> None:
        position = self._page_top(self.pages["overview"])
        memory = snapshot["memory"]
        logical = len(snapshot["percpu"])
        physical = psutil.cpu_count(logical=False) or logical
        self.cpu_card.update_metric(
            snapshot["cpu"],
            f"{snapshot['cpu']:.0f}%",
            f"{logical} logical  ·  {physical} cores",
        )
        self.mem_card.update_metric(
            memory.percent,
            f"{memory.percent:.0f}%",
            f"{format_bytes(memory.used)} used  ·  {format_bytes(memory.available)} free",
        )
        root_disk = snapshot["root_disk"]
        if root_disk is None:
            self.disk_card.update_metric(None, "N/A", "Root volume is not readable")
        else:
            self.disk_card.update_metric(
                root_disk.percent,
                f"{root_disk.percent:.0f}%",
                f"{format_bytes(root_disk.free)} free  ·  {self.monitor.root_dir}",
            )
        swap = snapshot["swap"]
        if swap.total <= 0:
            self.swap_card.update_metric(0, "0%", "No swap configured")
        else:
            self.swap_card.update_metric(
                swap.percent,
                f"{swap.percent:.0f}%",
                f"{format_bytes(swap.used)} of {format_bytes(swap.total)}",
            )

        self.cpu_chart.spark.set_values(self._hist_cpu)
        self.mem_chart.spark.set_values(self._hist_mem)
        self._render_cores(snapshot["percpu"])
        self._render_top_memory(snapshot)
        self._render_disks(snapshot["disks"])

        warnings = snapshot["warnings"]
        if warnings:
            extra = f"   (+{len(warnings) - 1} more)" if len(warnings) > 1 else ""
            self.alert_strip.configure(
                text=warnings[0] + extra,
                fg_color=DANGER_SOFT,
                text_color=DANGER,
            )
        else:
            self.alert_strip.configure(
                text="All monitored thresholds are within limits.",
                fg_color=OK_SOFT,
                text_color=OK,
            )
        self._keep_scroll(self.pages["overview"], position)

    def _render_cores(self, values: list[float]) -> None:
        if len(self._core_bars) != len(values):
            for child in self.core_host.winfo_children():
                child.destroy()
            self._core_bars = []
            columns = 4 if len(values) > 8 else max(1, min(len(values), 4))
            for index in range(columns):
                self.core_host.grid_columnconfigure(index, weight=1)
            for index in range(len(values)):
                cell = ctk.CTkFrame(self.core_host, fg_color="transparent")
                cell.grid(row=index // columns, column=index % columns, sticky="ew", padx=4, pady=4)
                label = ctk.CTkLabel(cell, text=f"CPU {index}", font=self.fonts["small"], text_color=MUTED)
                label.pack(anchor="w")
                bar = ctk.CTkProgressBar(cell, height=6, progress_color=ACCENT, fg_color=TRACK)
                bar.pack(fill="x", pady=(2, 0))
                bar.set(0)
                self._core_bars.append((label, bar))
        for index, ((label, bar), value) in enumerate(zip(self._core_bars, values)):
            label.configure(text=f"CPU {index}   {value:.0f}%")
            color = DANGER if value >= 90 else WARN if value >= 75 else ACCENT
            bar.configure(progress_color=color)
            bar.set(max(0.0, min(value / 100, 1.0)))

    def _render_top_memory(self, snapshot: dict) -> None:
        total = snapshot["memory"].total or 1
        ranked = sorted(snapshot["processes"], key=lambda row: row["mem"], reverse=True)[:5]
        for index, widgets in enumerate(self.top_rows):
            name, meta, bar = widgets
            if index >= len(ranked):
                name.configure(text=" ")
                meta.configure(text="")
                bar.set(0)
                continue
            row = ranked[index]
            name.configure(text=shorten(row["name"], 28))
            meta.configure(text=format_bytes(row["mem"]))
            bar.set(max(0.0, min(row["mem"] / total, 1.0)))

    def _render_disks(self, disks: list[dict]) -> None:
        key = tuple(disk["mount"] for disk in disks)
        if key != self._disk_key:
            for child in self.disk_list.winfo_children():
                child.destroy()
            self._disk_rows = []
            if not disks:
                ctk.CTkLabel(self.disk_list, text="No volumes reported.", text_color=MUTED).pack(anchor="w")
            for disk in disks:
                row = ctk.CTkFrame(self.disk_list, fg_color="transparent")
                row.pack(fill="x", pady=4)
                row.grid_columnconfigure(0, weight=1)
                title = ctk.CTkLabel(row, text="", font=self.fonts["body"], text_color=TEXT)
                title.grid(row=0, column=0, sticky="w")
                meta = ctk.CTkLabel(row, text="", font=self.fonts["small"], text_color=MUTED)
                meta.grid(row=0, column=1, sticky="e")
                bar = ctk.CTkProgressBar(row, height=6, progress_color=OK, fg_color=TRACK)
                bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(3, 0))
                self._disk_rows.append((title, meta, bar))
            self._disk_key = key
        for widgets, disk in zip(self._disk_rows, disks):
            title, meta, bar = widgets
            title.configure(text=f"{disk['mount']}   {disk['fstype']}")
            meta.configure(
                text=f"{disk['percent']:.0f}%   ·   {format_bytes(disk['free'])} free of {format_bytes(disk['total'])}"
            )
            color = DANGER if disk["percent"] >= 90 else WARN if disk["percent"] >= 75 else OK
            bar.configure(progress_color=color)
            bar.set(max(0.0, min(disk["percent"] / 100, 1.0)))

    def _visible_processes(self) -> list[dict]:
        rows = self._processes
        if self.process_filter == "hidden":
            rows = [row for row in rows if row["hidden"]]
        elif self.process_filter == "elevated":
            rows = [row for row in rows if row["elevated"]]
        elif self.process_filter == "network":
            rows = [row for row in rows if row["network"]]
        elif self.process_filter == "rising":
            rows = [row for row in rows if row.get("leak")]
        query = self.search_var.get().strip().lower()
        if query:
            rows = [row for row in rows if query in row["search"]]

        def sort_key(row: dict):
            value = row.get(self.sort_col) if self.sort_col != "flags" else self._flag_text(row)
            if value is None:
                value = -1
            if isinstance(value, str):
                return (value.lower(), row["pid"])
            return (value, row["pid"])

        return sorted(rows, key=sort_key, reverse=self.sort_desc)

    def _flag_text(self, row: dict) -> str:
        flags = []
        if row["hidden"]:
            flags.append("Hidden")
        if row.get("leak"):
            flags.append("Rising")
        if row["elevated"]:
            flags.append("Elevated")
        if row["pid"] in self._new_until:
            flags.append("New")
        return ", ".join(flags)

    def _row_tag(self, row: dict) -> str:
        if row["hidden"]:
            return "hidden"
        if row.get("leak"):
            return "leak"
        if row["elevated"]:
            return "elevated"
        if row["pid"] in self._new_until:
            return "new"
        return ""

    def _refresh_processes(self) -> None:
        if not hasattr(self, "process_tree"):
            return
        rows = self._visible_processes()
        items = []
        for row in rows:
            items.append(
                (
                    str(row["pid"]),
                    (
                        row["pid"],
                        row["name"],
                        row["user"],
                        f"{row['cpu']:.1f}%",
                        format_bytes(row["mem"]),
                        format_rate(row["disk"]) if row.get("disk") is not None else "—",
                        format_rate(row["net"]) if row.get("net") is not None else (
                            f"{row['conns']} conn" if row.get("conns") else "—"
                        ),
                        self._flag_text(row) or "—",
                    ),
                    self._row_tag(row),
                )
            )
        self._sync_tree(self.process_tree, items)
        self.process_count.configure(text=f"{len(rows)} shown   ·   {len(self._processes)} running")
        self._refresh_detail(refetch=False)

    def _sync_tree(self, tree: ttk.Treeview, items: list[tuple]) -> None:
        view = tree.yview()
        wanted = []
        seen = set()
        selected = tree.selection()
        for iid, values, tag in items:
            iid = str(iid)
            seen.add(iid)
            tags = (tag,) if tag else ()
            if tree.exists(iid):
                tree.item(iid, values=values, tags=tags)
            else:
                tree.insert("", "end", iid=iid, values=values, tags=tags)
            wanted.append(iid)
        for iid in tree.get_children():
            if iid not in seen:
                tree.delete(iid)
        current = list(tree.get_children())
        if current != wanted:
            for index, iid in enumerate(wanted):
                tree.move(iid, "", index)
        top = view[0] if view else 0

        def restore(tree=tree, top=top, selected=selected) -> None:
            try:
                if selected and tree.exists(selected[0]) and tree.selection() != selected:
                    tree.selection_set(selected[0])
                tree.yview_moveto(top)
            except tk.TclError:
                return

        self.after_idle(restore)

    def _keep_scroll(self, page, position: float | None) -> None:
        if position is None:
            return
        self.after_idle(lambda: self._restore_page(page, position))
        self.after(80, lambda: self._restore_page(page, position))

    def _page_top(self, page) -> float | None:
        canvas = getattr(page, "_parent_canvas", None)
        if canvas is None:
            return None
        try:
            return canvas.yview()[0]
        except tk.TclError:
            return None

    def _restore_page(self, page, position: float | None) -> None:
        canvas = getattr(page, "_parent_canvas", None)
        if canvas is not None and position is not None:
            canvas.yview_moveto(position)

    def _refresh_detail(self, refetch: bool) -> None:
        selected = self.process_tree.selection()
        if not selected:
            self.detail.configure(text="Select a process to see its path, command line, and elevation.")
            self._detail_pid = None
            self._selected_pid = None
            self._selected_exe = ""
            self._set_process_actions(False)
            return
        try:
            pid = int(selected[0])
        except ValueError:
            return
        row = self._row_by_pid.get(pid)
        if row is None:
            return
        if refetch or self._detail_pid != pid:
            self._detail_pid = pid
            self.action_note.configure(text="")
            self._detail_static = self._inspect(pid, row)
        self._selected_pid = pid
        self._set_process_actions(True)
        flags = self._flag_text(row)
        flag_line = f"\nFlags: {flags}" if flags else ""
        self.detail.configure(
            text=(
                f"{row['name']}   ·   PID {pid}   ·   {row['user']}\n"
                f"{self._detail_static}\n"
                f"CPU {row['cpu']:.1f}%    Memory {format_bytes(row['mem'])}"
                f"{flag_line}"
            )
        )

    def _inspect(self, pid: int, row: dict) -> str:
        name = row.get("name") or "This process"
        if is_windows_component(name, pid):
            self._selected_exe = ""
            return (
                f"{name} is part of Windows, not a program you installed.\n"
                "It has no file and no folder. Task Manager cannot open a location for it either.\n"
                "A start time of 1970 means Windows did not report one."
            )
        lines = []
        path = row.get("exe") or ""
        if not (path and os.path.isabs(path) and os.path.exists(path)):
            resolved = image_path(pid)
            if resolved:
                path = resolved
        self._selected_exe = path if path and os.path.isabs(path) else ""
        if self._selected_exe and os.path.isfile(self._selected_exe):
            lines.append(self._selected_exe)
        elif self._selected_exe:
            lines.append(f"{self._selected_exe}  (the file is not on disk)")
        else:
            lines.append("No program file is available for this process.")
        try:
            proc = psutil.Process(pid)
        except (psutil.Error, OSError):
            proc = None
        if proc is not None:
            try:
                command = " ".join(proc.cmdline()).replace("\n", " ").strip()
                lines.append(shorten(command, 320) if command else "Command line was not shared.")
            except (psutil.Error, OSError):
                lines.append("Command line was not shared. Restart as administrator to read it.")
            bits = []
            try:
                bits.append(f"Status {proc.status()}")
            except (psutil.Error, OSError):
                bits.append("Status was not shared")
            try:
                started_at = proc.create_time()
                if started_at >= 315532800:
                    started = datetime.fromtimestamp(started_at).strftime("%Y-%m-%d %H:%M:%S")
                    bits.append(f"started {started}")
                else:
                    bits.append("start time was not reported")
            except (psutil.Error, OSError, OverflowError):
                bits.append("start time was not reported")
            try:
                bits.append(f"{proc.num_threads()} threads")
            except (psutil.Error, OSError):
                bits.append("thread count was not shared")
            try:
                parent = proc.ppid()
                if parent:
                    bits.append(f"parent {parent}")
            except (psutil.Error, OSError):
                pass
            lines.append("   ·   ".join(bits))
            try:
                lines.append(f"Working folder: {proc.cwd()}")
            except (psutil.Error, OSError):
                lines.append("Working folder was not shared by this program.")
        traffic = {}
        if self._snapshot:
            for item in self._snapshot.get("traffic") or []:
                if item["pid"] == pid:
                    traffic = item
                    break
        if traffic:
            rate = ""
            if traffic.get("down") is not None:
                rate = f"   ·   down {format_rate(traffic['down'])}   ·   up {format_rate(traffic['up'])}"
            lines.append(f"Network: {traffic['connections']} connections   ·   {traffic['peers']}{rate}")
        else:
            lines.append("Network: no TCP connections in the latest sample.")
        elevated = token_elevated(pid)
        if elevated is True:
            lines.append("Token: elevated")
        elif elevated is False:
            lines.append("Token: standard")
        else:
            lines.append("Token: elevation was not shared.")
        return "\n".join(lines)

    def _update_network(self, snapshot: dict) -> None:
        position = self._page_top(self.pages["network"])
        self.down_card.value.configure(text=format_rate(snapshot["down"]))
        self.down_card.total.configure(text=f"Total received  {format_bytes(snapshot['received'])}")
        self.up_card.value.configure(text=format_rate(snapshot["up"]))
        self.up_card.total.configure(text=f"Total sent  {format_bytes(snapshot['sent'])}")
        self.down_chart.spark.set_values(self._hist_down)
        self.up_chart.spark.set_values(self._hist_up)
        if snapshot["connections_limited"]:
            access = "Connection details are limited for this account."
        else:
            access = f"{snapshot['established']} established   ·   {snapshot['listening']} listening"
        self.conn_label.configure(text=access)

        traffic = snapshot.get("traffic") or []
        limited = bool(snapshot.get("traffic_limited"))
        if limited:
            self.traffic_tree.heading("down", text="")
            self.traffic_tree.heading("up", text="")
            self.traffic_tree.column("down", width=0, minwidth=0, stretch=False)
            self.traffic_tree.column("up", width=0, minwidth=0, stretch=False)
            self.traffic_note.configure(
                text="Who is connected is listed below. Per-program download and upload need Restart as administrator. The totals at the top are already live."
            )
        else:
            self.traffic_tree.heading("down", text="Download")
            self.traffic_tree.heading("up", text="Upload")
            self.traffic_tree.column("down", width=120, minwidth=80, stretch=False)
            self.traffic_tree.column("up", width=120, minwidth=80, stretch=False)
            if any(row.get("measured") for row in traffic):
                self.traffic_note.configure(text="Download and upload are the TCP bytes for each program.")
            else:
                self.traffic_note.configure(text="Waiting for a second sample before the rates can be calculated.")
        traffic_items = []
        for row in traffic:
            down = format_rate(row["down"]) if row.get("down") is not None else ""
            up = format_rate(row["up"]) if row.get("up") is not None else ""
            traffic_items.append(
                (
                    f"t{row['pid']}",
                    (row["name"], row["pid"], down, up, row["connections"], row["peers"]),
                    "",
                )
            )
        self._sync_tree(self.traffic_tree, traffic_items)

        listener_items = [
            (f"p{item['port']}-{item['pid']}", (item["port"], item["name"], item["pid"]), "")
            for item in snapshot["listeners"]
        ]
        self._sync_tree(self.listener_tree, listener_items)

        items = []
        for index, nic in enumerate(snapshot["interfaces"]):
            items.append(
                (
                    f"nic{index}",
                    (
                        nic["name"],
                        "Up" if nic["up"] else "Down",
                        nic["address"],
                        format_rate(nic["down"]),
                        format_rate(nic["up_rate"]),
                        format_bytes(nic["received"]),
                        format_bytes(nic["sent"]),
                    ),
                    "" if nic["up"] else "down",
                )
            )
        self._sync_tree(self.nic_tree, items)
        self._keep_scroll(self.pages["network"], position)

    def _alert_entries(self, snapshot: dict) -> list[dict]:
        entries = []
        seen = set()
        for row in snapshot["processes"]:
            if not row.get("leak"):
                continue
            seen.add(row["pid"])
            entries.append(
                {
                    "pid": row["pid"],
                    "title": row["name"],
                    "detail": (
                        f"Memory keeps rising. PID {row['pid']}  ·  now {format_bytes(row['mem'])}"
                        f"  ·  gained {format_bytes(row.get('growth') or 0)}"
                    ),
                }
            )
        for row in snapshot["processes"]:
            growth = row.get("handle_growth") or 0
            if growth < 250:
                continue
            seen.add(row["pid"])
            handles = row.get("handles")
            entries.append(
                {
                    "pid": row["pid"],
                    "title": row["name"],
                    "detail": (
                        f"Handles keep opening. PID {row['pid']}  ·  {handles} open  ·  {growth:+d} since the first sample"
                    ),
                }
            )
        for warning in snapshot["warnings"]:
            if "gaining memory" in warning or "opening handles" in warning:
                continue
            entries.append({"pid": None, "title": warning, "detail": "This is a machine limit, not one program."})
        return entries

    def _open_process(self, pid: int) -> None:
        self.process_filter = "all"
        self.filter_buttons.set("All")
        if self.search_var.get():
            self.search_var.set("")
        self.show_page("processes")
        self._refresh_processes()
        iid = str(pid)
        if not self.process_tree.exists(iid):
            self.action_note.configure(text="That process has already exited.")
            return
        self.process_tree.selection_set(iid)
        self.process_tree.focus(iid)
        self.process_tree.see(iid)
        self._refresh_detail(True)

    def _update_alerts(self, snapshot: dict) -> None:
        position = self._page_top(self.pages["alerts"])
        entries = self._alert_entries(snapshot)
        key = tuple((item["pid"], item["title"], item["detail"]) for item in entries)
        if key == self._alert_key:
            return
        self._alert_key = key
        for child in self.alert_host.winfo_children():
            child.destroy()
        if not entries:
            card = ctk.CTkFrame(self.alert_host, fg_color=OK_SOFT, corner_radius=12)
            card.pack(fill="x", pady=4)
            ctk.CTkLabel(
                card,
                text="No threshold alerts. CPU, memory, disk, and swap are inside the limits above.",
                font=self.fonts["body"],
                text_color=OK,
                wraplength=860,
                justify="left",
            ).pack(anchor="w", padx=16, pady=14)
            self._keep_scroll(self.pages["alerts"], position)
            return
        for item in entries:
            card = ctk.CTkFrame(self.alert_host, fg_color=DANGER_SOFT, corner_radius=12)
            card.pack(fill="x", pady=4)
            body = ctk.CTkFrame(card, fg_color="transparent")
            body.pack(side="left", fill="x", expand=True, padx=16, pady=12)
            title = ctk.CTkLabel(
                body,
                text=item["title"],
                font=self.fonts["body"],
                text_color=DANGER,
                anchor="w",
                justify="left",
            )
            title.pack(anchor="w")
            detail = ctk.CTkLabel(
                body,
                text=item["detail"],
                font=self.fonts["small"],
                text_color=TEXT,
                anchor="w",
                justify="left",
                wraplength=760,
            )
            detail.pack(anchor="w", pady=(2, 0))
            if item["pid"] is not None:
                pid = item["pid"]
                button = ctk.CTkButton(
                    card,
                    text="Open",
                    width=88,
                    height=32,
                    fg_color=ACCENT,
                    hover_color=ACCENT,
                    command=lambda process_id=pid: self._open_process(process_id),
                )
                button.pack(side="right", padx=16, pady=12)
                for widget in (card, body, title, detail):
                    widget.bind("<Button-1>", lambda _event, process_id=pid: self._open_process(process_id))
        self._keep_scroll(self.pages["alerts"], position)

    def _update_memory(self, snapshot: dict) -> None:
        memory = snapshot["memory"]
        swap = snapshot["swap"]
        self.ram_label.configure(
            text=f"RAM   {memory.percent:.0f}%   ·   {format_bytes(memory.used)} of {format_bytes(memory.total)}"
        )
        self.ram_bar.set(max(0.0, min(memory.percent / 100, 1.0)))
        if swap.total <= 0:
            self.swap_label.configure(text="Swap   not configured")
            self.swap_bar.set(0)
        else:
            self.swap_label.configure(
                text=f"Swap   {swap.percent:.0f}%   ·   {format_bytes(swap.used)} of {format_bytes(swap.total)}"
            )
            self.swap_bar.set(max(0.0, min(swap.percent / 100, 1.0)))

        total = memory.total or 1
        ranked = sorted(snapshot["processes"], key=lambda row: row["mem"], reverse=True)[:25]
        heavy = sum(1 for row in snapshot["processes"] if row["mem"] >= HEAVY_BYTES)
        self.memory_summary.configure(
            text=(
                f"{heavy} processes are above 500 MB. "
                "The table shows the 25 largest. High use is a review candidate, not proof of a leak."
            )
        )
        items = []
        for row in ranked:
            if row.get("leak"):
                note = f"Rising {format_bytes(row.get('growth') or 0)}"
            elif row["mem"] >= HEAVY_BYTES:
                note = "Over 500 MB"
            else:
                note = ""
            items.append(
                (
                    f"m{row['pid']}",
                    (
                        row["pid"],
                        row["name"],
                        format_bytes(row["mem"]),
                        f"{(row['mem'] / total) * 100:.1f}%",
                        note or "—",
                    ),
                    "heavy" if note else "",
                )
            )
        self._sync_tree(self.memory_tree, items)

    def _update_investigate(self, snapshot: dict) -> None:
        position = self._page_top(self.pages["investigate"])
        pressure = snapshot.get("pressure") or {}
        memory = snapshot["memory"]
        total = memory.total or 1
        cached = pressure.get("cache_bytes")
        if cached:
            self.cache_card.update_metric(cached / total * 100, format_bytes(cached), pressure.get("cache_note") or "")
        else:
            self.cache_card.update_metric(None, "—", pressure.get("cache_note") or "Cache is not reported.")

        drop_rate = pressure.get("drop_rate") or 0
        error_rate = pressure.get("error_rate") or 0
        if drop_rate >= 1:
            buffer_text = f"{drop_rate:.1f}/s"
            buffer_sub = "Packets dropped by the interface"
        elif error_rate >= 1:
            buffer_text = f"{error_rate:.1f}/s"
            buffer_sub = "Interface errors"
        else:
            buffer_text = "0/s"
            buffer_sub = "No buffer drops or interface errors"
        self.buffer_card.update_metric(min(drop_rate / 20, 1) * 100, buffer_text, buffer_sub)

        busy = pressure.get("disk_busy")
        if busy is None:
            self.queue_card.update_metric(None, "—", "Waiting for a second disk sample")
        else:
            self.queue_card.update_metric(busy, f"{busy:.0f}%", "Share of time the disk was busy")

        gpus = snapshot.get("gpus") or []
        if gpus:
            gpu = gpus[0]
            util = gpu["util"] if gpu["util"] is not None else 0
            vram = ""
            if gpu["mem_total"]:
                vram = f"  ·  {format_bytes(gpu['mem_used'])} / {format_bytes(gpu['mem_total'])}"
            extra = f"  ·  {len(gpus)} GPUs" if len(gpus) > 1 else ""
            self.gpu_card.update_metric(util, f"{util:.0f}%", f"{shorten(gpu['name'], 28)}{vram}{extra}")
        else:
            self.gpu_card.update_metric(None, "—", snapshot.get("gpu_note") or "No GPU reading")

        findings = self._findings(snapshot)
        key = tuple(findings)
        if key != self._finding_key:
            self._finding_key = key
            for child in self.finding_host.winfo_children():
                child.destroy()
            for kind, text in findings:
                color = OK if kind == "ok" else DANGER if kind == "bad" else WARN
                soft = OK_SOFT if kind == "ok" else DANGER_SOFT if kind == "bad" else ("#fff4e5", "#3a2e14")
                card = ctk.CTkFrame(self.finding_host, fg_color=soft, corner_radius=12)
                card.pack(fill="x", pady=4)
                ctk.CTkLabel(
                    card,
                    text=text,
                    font=self.fonts["body"],
                    text_color=color,
                    wraplength=860,
                    justify="left",
                ).pack(anchor="w", padx=16, pady=12)

        suspects = [
            row
            for row in snapshot["processes"]
            if row.get("leak") or (row.get("handle_growth") or 0) >= 250
        ]
        suspects.sort(key=lambda row: row.get("growth") or 0, reverse=True)
        if suspects:
            self.leak_summary.configure(
                text="These processes gained memory on most samples, or their handle count jumped."
            )
        else:
            self.leak_summary.configure(
                text="Nothing is climbing yet. A large process is not a leak until its memory keeps rising."
            )
        items = []
        for row in suspects[:12]:
            handles = row.get("handles")
            growth_handles = row.get("handle_growth")
            if handles is None:
                handle_text = "—"
            elif growth_handles:
                handle_text = f"{handles} ({growth_handles:+d})"
            else:
                handle_text = str(handles)
            note = "Memory still rising" if row.get("leak") else "Handles still opening"
            items.append(
                (
                    f"k{row['pid']}",
                    (row["pid"], row["name"], format_bytes(row.get("growth") or 0), handle_text, note),
                    "leak",
                )
            )
        self._sync_tree(self.leak_tree, items)
        self._keep_scroll(self.pages["investigate"], position)

    def _findings(self, snapshot: dict) -> list[tuple[str, str]]:
        pressure = snapshot.get("pressure") or {}
        findings = []
        busy = pressure.get("disk_busy")
        if busy is not None and busy >= 85:
            findings.append(("warn", f"The disk queue is busy {busy:.0f}% of the time. Reads and writes are waiting."))
        drop_rate = pressure.get("drop_rate") or 0
        error_rate = pressure.get("error_rate") or 0
        if drop_rate >= 1:
            findings.append(("bad", f"Network buffers dropped {drop_rate:.1f} packets each second."))
        elif error_rate >= 1:
            findings.append(("bad", f"Network interfaces reported {error_rate:.1f} errors each second."))
        leaks = [row for row in snapshot["processes"] if row.get("leak")]
        if leaks:
            names = ", ".join(row["name"] for row in leaks[:3])
            word = "process" if len(leaks) == 1 else "processes"
            findings.append(("warn", f"{len(leaks)} {word} keep gaining memory: {names}."))
        growing = [row for row in snapshot["processes"] if (row.get("handle_growth") or 0) >= 250]
        if growing:
            names = ", ".join(row["name"] for row in growing[:3])
            word = "process" if len(growing) == 1 else "processes"
            findings.append(("warn", f"{len(growing)} {word} are opening handles faster than they close them: {names}."))
        for gpu in snapshot.get("gpus") or []:
            if gpu["util"] is not None and gpu["util"] >= 95:
                findings.append(("warn", f"{gpu['name']} is at {gpu['util']:.0f}% GPU use."))
            total = gpu["mem_total"] or 0
            if total and gpu["mem_used"] / total >= 0.9:
                findings.append(("warn", f"{gpu['name']} video memory is nearly full."))
        cached = pressure.get("cache_bytes") or 0
        memory = snapshot["memory"]
        if cached and memory.total and cached / memory.total >= 0.45 and memory.percent >= 90:
            findings.append(("warn", "Most of RAM is file cache while the machine is already short on memory."))
        if not findings:
            findings.append(("ok", "No rising leak, full cache, buffer drop, disk queue, or GPU spike is standing out."))
        return findings


def main() -> None:
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")
    app = MonitorDashboard()
    app.mainloop()


if __name__ == "__main__":
    main()
