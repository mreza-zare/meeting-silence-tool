#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Core helpers for meeting-silence-tool: probing, VAD analysis, cache, plans."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
MODEL_PATH = APP_DIR / "silero_vad.onnx"
REPORTS_DIR = APP_DIR / "reports"
CACHE_DIR = REPORTS_DIR / "cache"
CUT_DONE_DIR = CACHE_DIR / "cut_done"
LOGS_DIR = REPORTS_DIR / "logs"
OUTPUT_DIR = APP_DIR / "output"
SCAN_ERRORS_FILE = REPORTS_DIR / "scan_errors.json"

# Optional default scan folders, e.g. MEETING_SILENCE_ROOTS="D:\Meetings;E:\More meetings".
DEFAULT_ROOTS = [
    p.strip()
    for p in os.environ.get("MEETING_SILENCE_ROOTS", "").split(os.pathsep)
    if p.strip()
]
MEDIA_EXTS = {
    ".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".ts",
    ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".flac", ".wma",
}

CACHE_VERSION = 2
SR = 16000
WIN = 512
WIN_T = WIN / SR  # 32 ms
DEAD_DB = -65.0       # windows quieter than this cannot contain speech -> skip model
CLOSE_GAP = 0.45      # merge speech runs separated by less than this (seconds)
VAD_PAD = 0.15        # small safety pad around speech runs (seconds)

DEFAULT_MIN_SILENCE = 300.0   # 5 minutes
DEFAULT_PAD = 0.4             # keep 0.4 s of room tone around speech when cutting
DEFAULT_THRESHOLD = 0.5
DEFAULT_WORKERS = 0            # 0 = auto: physical cores, capped by free RAM and pending files
WORKER_MEM_MB = 300            # conservative RAM budget per worker (incl. its ffmpeg child)
RAM_RESERVE_MIN_MB = 768       # free RAM kept for the OS and foreground apps
RAM_RESERVE_FRAC = 0.15

_BIN_CACHE: dict[str, str] = {}


def ensure_dirs() -> None:
    for d in (REPORTS_DIR, CACHE_DIR, CUT_DONE_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def find_bin(name: str) -> str:
    if name in _BIN_CACHE:
        return _BIN_CACHE[name]
    candidates = [
        os.environ.get(name.upper()),
        shutil.which(name),
        rf"D:\Shotcut\{name}.exe",
        rf"C:\ProgramData\chocolatey\bin\{name}.exe",
        rf"C:\ffmpeg\bin\{name}.exe",
    ]
    for c in candidates:
        if c and Path(c).is_file():
            _BIN_CACHE[name] = c
            return c
    raise RuntimeError(
        f"{name} was not found. Install ffmpeg or set the {name.upper()} environment variable."
    )


# ----------------------------------------------------------------------------
# System resources / worker planning
# ----------------------------------------------------------------------------

def physical_core_count() -> int:
    """Best-effort physical CPU core count (falls back to the logical count)."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            length = wintypes.DWORD(0)
            k32.GetLogicalProcessorInformation(None, ctypes.byref(length))
            if length.value:
                buf = (ctypes.c_byte * length.value)()
                if k32.GetLogicalProcessorInformation(buf, ctypes.byref(length)):
                    class _SLPI(ctypes.Structure):
                        _fields_ = [("mask", ctypes.c_size_t),
                                    ("relationship", ctypes.c_int),
                                    ("info", ctypes.c_byte * 16)]
                    size = ctypes.sizeof(_SLPI)
                    entries = (_SLPI * (length.value // size)).from_buffer(buf)
                    # RelationProcessorCore == 0; each entry is one physical core.
                    cores = sum(1 for e in entries if e.relationship == 0)
                    if cores > 0:
                        return cores
        elif Path("/proc/cpuinfo").is_file():
            pairs = set()
            phys = core = None
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("physical id"):
                    phys = line.split(":", 1)[1].strip()
                elif line.startswith("core id"):
                    core = line.split(":", 1)[1].strip()
                    pairs.add((phys, core))
            if pairs:
                return len(pairs)
        elif sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "hw.physicalcpu"], capture_output=True,
                                 text=True, timeout=5).stdout.strip()
            if out.isdigit() and int(out) > 0:
                return int(out)
    except Exception:
        pass
    return os.cpu_count() or 1


def memory_status_mb() -> tuple[float | None, float | None]:
    """Return (total_mb, available_mb) of physical RAM, or (None, None) if unknown."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            class _MEMSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            ms = _MEMSTATUSEX()
            ms.dwLength = ctypes.sizeof(ms)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                mb = 1024.0 * 1024.0
                return ms.ullTotalPhys / mb, ms.ullAvailPhys / mb
        elif Path("/proc/meminfo").is_file():
            vals = {}
            for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts:
                    vals[key] = float(parts[0]) / 1024.0
            total = vals.get("MemTotal")
            avail = vals.get("MemAvailable", vals.get("MemFree"))
            if total and avail is not None:
                return total, avail
        elif sys.platform == "darwin":
            try:
                import psutil  # optional fallback; not required on Windows/Linux
                vm = psutil.virtual_memory()
                return vm.total / 2**20, vm.available / 2**20
            except Exception:
                return None, None
    except Exception:
        pass
    return None, None


def plan_workers(pending_count: int, requested: int = 0) -> dict:
    """Pick scan worker processes from CPU cores, free RAM and pending files.

    Auto mode (requested <= 0): one worker per physical core (each worker runs a
    single-threaded VAD session; SMT/logical threads gave no speedup for this
    workload), capped by a conservative RAM budget that always leaves a reserve
    for the OS/foreground apps, and by the number of pending files.
    Manual mode (requested > 0): honour the requested count, capped by pending files.
    """
    pending = max(0, int(pending_count))
    logical = os.cpu_count() or 1
    physical = max(1, physical_core_count())
    total_mb, avail_mb = memory_status_mb()
    info = {
        "mode": "manual" if requested and int(requested) > 0 else "auto",
        "workers": 0, "pending": pending,
        "physical": physical, "logical": logical,
        "ram_total_mb": total_mb, "ram_avail_mb": avail_mb,
        "cpu_limit": physical, "mem_limit": None,
    }
    if not pending:
        return info
    if info["mode"] == "manual":
        info["workers"] = max(1, min(int(requested), pending))
        return info
    workers = min(physical, pending)
    if total_mb and avail_mb is not None:
        reserve = max(float(RAM_RESERVE_MIN_MB), float(total_mb) * RAM_RESERVE_FRAC)
        mem_limit = int(max(0.0, float(avail_mb) - reserve) // WORKER_MEM_MB)
        info["mem_limit"] = max(1, mem_limit)
        workers = min(workers, info["mem_limit"])
    info["workers"] = max(1, workers)
    return info


def lower_process_priority() -> None:
    """Run background workers at below-normal priority so the desktop stays responsive."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.SetPriorityClass.restype = wintypes.BOOL
            k32.SetPriorityClass(k32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)
        else:
            os.nice(5)
    except Exception:
        pass


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def fmt_hms(seconds: float, always_hours: bool = False) -> str:
    if seconds is None:
        return "-"
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h or always_hours:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def fmt_clock(seconds: float) -> str:
    """HH:MM:SS for positions in a file."""
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def fmt_clock_exact(seconds: float) -> str:
    """HH:MM:SS (with fractional seconds when non-integer) for editable cut bounds."""
    ms = max(0, int(round(float(seconds) * 1000.0)))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, frac = divmod(rem, 1000)
    if frac == 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{h:02d}:{m:02d}:{s:02d}.{f'{frac:03d}'.rstrip('0')}"


def parse_clock(text: str) -> float:
    """Parse HH:MM:SS(.ms), MM:SS(.ms), or plain seconds into a non-negative float."""
    s = str(text or "").strip().replace(",", ".")
    if not s:
        raise ValueError("empty time value")
    parts = s.split(":")
    if len(parts) > 3:
        raise ValueError(f"invalid time {text!r}; use HH:MM:SS, MM:SS, or seconds")
    try:
        vals = [float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"invalid time {text!r}; use HH:MM:SS, MM:SS, or seconds") from exc
    if any(not math.isfinite(v) or v < 0 for v in vals):
        raise ValueError(f"time must be a non-negative finite value: {text!r}")
    if len(vals) == 3:
        h, m, sec = vals
        if m >= 60 or sec >= 60:
            raise ValueError(f"invalid time {text!r}; minutes and seconds must be < 60")
        return h * 3600.0 + m * 60.0 + sec
    if len(vals) == 2:
        m, sec = vals
        if sec >= 60:
            raise ValueError(f"invalid time {text!r}; seconds must be < 60")
        return m * 60.0 + sec
    return vals[0]


def natural_key(s: str):
    parts = re.split(r"(\d+)", s or "")
    return [(0, int(p)) if p.isdigit() else (1, p.lower()) for p in parts]


def split_root(path: str) -> tuple[str, str]:
    """Split an absolute path into (root folder = drive + first folder, relative path)."""
    path = os.path.abspath(path)
    drive, rest = os.path.splitdrive(path)
    parts = [p for p in rest.replace("/", "\\").split("\\") if p]
    if parts:
        root = drive + "\\" + parts[0]
        rel = "\\".join(parts[1:])
    else:
        root = drive + "\\"
        rel = ""
    return root, rel


def read_json(path: Path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding=encoding, newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def write_json(path: Path, data) -> None:
    write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


@contextmanager
def file_lock(name: str, timeout: float = 60.0):
    """OS-backed cross-process lock under REPORTS_DIR/.locks (auto-released on crash/kill)."""
    lock_dir = REPORTS_DIR / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    path = lock_dir / f"{name}.lock"
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR)
    locked = False
    try:
        if os.fstat(fd).st_size == 0:
            try:
                os.write(fd, b"\0")
            except OSError:
                pass
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"lock busy: {name}") from exc
                time.sleep(0.05)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


def update_scan_errors(resolved: set[str], failed: dict[str, dict]) -> dict:
    """Merge per-session scan error deltas safely across concurrent processes."""
    with file_lock("scan_errors", timeout=30.0):
        current = read_json(SCAN_ERRORS_FILE, {})
        if not isinstance(current, dict):
            current = {}
        for p in resolved:
            current.pop(p, None)
        current.update(failed)
        write_json(SCAN_ERRORS_FILE, current)
        return current


def append_log(name: str, line: str) -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOGS_DIR / name, "a", encoding="utf-8") as f:
        f.write(f"{now_iso()} {line}\n")


# ----------------------------------------------------------------------------
# Cache
# ----------------------------------------------------------------------------

def cache_key(path: str) -> str:
    norm = os.path.normcase(os.path.abspath(path))
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def cache_path_for(path: str) -> Path:
    return CACHE_DIR / f"{cache_key(path)}.json"


def load_cache_entry(path: str):
    return read_json(cache_path_for(path))


def load_all_cache() -> list[dict]:
    out = []
    if not CACHE_DIR.is_dir():
        return out
    for f in CACHE_DIR.glob("*.json"):
        e = read_json(f)
        if isinstance(e, dict) and e.get("ok"):
            out.append(e)
    return out


def prune_missing_cache() -> int:
    """Move cache entries whose source file no longer exists into cache/cut_done."""
    if not CACHE_DIR.is_dir():
        return 0
    CUT_DONE_DIR.mkdir(parents=True, exist_ok=True)
    moved = 0
    for f in list(CACHE_DIR.glob("*.json")):
        e = read_json(f)
        if not isinstance(e, dict):
            continue
        p = e.get("path")
        if p and not os.path.isfile(str(p)):
            try:
                os.replace(f, CUT_DONE_DIR / f.name)
                moved += 1
            except OSError:
                pass
    return moved


def save_cache_entry(entry: dict) -> None:
    write_json(cache_path_for(entry["path"]), entry)


def cache_valid(entry, path: str, st: os.stat_result, threshold: float) -> bool:
    if not isinstance(entry, dict) or not entry.get("ok"):
        return False
    if entry.get("v") != CACHE_VERSION:
        return False
    if entry.get("size") != st.st_size:
        return False
    if abs(float(entry.get("mtime", -1)) - st.st_mtime) > 0.01:
        return False
    params = entry.get("params") or {}
    if abs(float(params.get("threshold", -1)) - threshold) > 1e-9:
        return False
    if abs(float(params.get("dead_db", 999)) - DEAD_DB) > 1e-9:
        return False
    return True


# ----------------------------------------------------------------------------
# Media discovery / probing
# ----------------------------------------------------------------------------

_OLD_BACKUP_RE = re.compile(r" - old(?:[2-9]|[1-9]\d+)?$", re.IGNORECASE)
# Ignore backup/sample folders created by media-archive-compressor
EXCLUDED_ARCHIVE_DIRS = {"_backup_originals", "_test_comparison", "_profile_samples"}


def is_old_backup(path: str) -> bool:
    """True for untouched cut-gaps backups named '<stem> - old.<ext>' (or ' - old2')."""
    return bool(_OLD_BACKUP_RE.search(Path(path).stem))


def _resolve_lnk_targets(lnk_paths: list[str]) -> dict[str, str]:
    """Batch-resolve Windows .lnk shortcut targets via PowerShell WScript.Shell."""
    if os.name != "nt" or not lnk_paths:
        return {}
    # Pass paths via UTF-8 stdin JSON to avoid command injection and preserve Unicode paths.
    ps = (
        "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "$raw = [Console]::In.ReadToEnd() | ConvertFrom-Json; "
        "$paths = if ($raw -is [array]) { $raw } else { @($raw) }; "
        "$sh = New-Object -ComObject WScript.Shell; "
        "$out = @{}; "
        "foreach ($p in $paths) { "
        "  try { $t = $sh.CreateShortcut([string]$p).TargetPath; "
        "        if ($t) { $out[[string]$p] = [string]$t } } catch {} "
        "}; "
        "$out | ConvertTo-Json -Compress"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            input=json.dumps(lnk_paths, ensure_ascii=False).encode("utf-8"),
            capture_output=True, timeout=30,
        )
        if r.returncode != 0 or not r.stdout:
            return {}
        data = json.loads(r.stdout.decode("utf-8", "replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def discover(roots: list[str], follow_shortcuts: bool = True) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    visited_dirs: set[str] = set()
    pending_dirs: list[str] = []
    pending_lnks: list[str] = []
    seen_lnks: set[str] = set()

    def _add_file(path: str, *, allow_old: bool = False) -> None:
        ext = os.path.splitext(path)[1].lower()
        if ext not in MEDIA_EXTS:
            return
        if not allow_old and is_old_backup(path):
            return
        ap = os.path.abspath(path)
        k = os.path.normcase(os.path.realpath(ap))
        if k not in seen:
            seen.add(k)
            found.append(ap)

    def _queue_lnk(path: str) -> None:
        ap = os.path.abspath(path)
        k = os.path.normcase(os.path.realpath(ap))
        if k not in seen_lnks:
            seen_lnks.add(k)
            pending_lnks.append(ap)

    for root in roots:
        root = os.path.abspath(root)
        if os.path.isfile(root):
            if os.path.splitext(root)[1].lower() in MEDIA_EXTS:
                _add_file(root, allow_old=True)
            elif follow_shortcuts and root.lower().endswith(".lnk"):
                _queue_lnk(root)
            continue
        if not os.path.isdir(root):
            print(f"[warn] path not found: {root}")
            continue
        pending_dirs.append(root)

    while pending_dirs or pending_lnks:
        dirs_batch, pending_dirs = pending_dirs, []
        for d in dirs_batch:
            dk = os.path.normcase(os.path.realpath(d))
            if dk in visited_dirs:
                continue
            for dp, dn, fn in os.walk(d):
                dpk = os.path.normcase(os.path.realpath(dp))
                if dpk in visited_dirs:
                    dn[:] = []
                    continue
                visited_dirs.add(dpk)
                dn[:] = [
                    sub for sub in dn
                    if not sub.startswith(".")
                    and sub not in ("$RECYCLE.BIN", "System Volume Information")
                    and sub not in EXCLUDED_ARCHIVE_DIRS
                    and os.path.normcase(os.path.realpath(os.path.join(dp, sub))) not in visited_dirs
                ]
                for f in fn:
                    low = f.lower()
                    ext = os.path.splitext(low)[1]
                    if ext in MEDIA_EXTS and not is_old_backup(f):
                        _add_file(os.path.join(dp, f))
                    elif follow_shortcuts and ext == ".lnk":
                        _queue_lnk(os.path.join(dp, f))

        if follow_shortcuts and pending_lnks:
            lnk_batch, pending_lnks = pending_lnks, []
            targets = _resolve_lnk_targets(lnk_batch)
            for lp in lnk_batch:
                target = targets.get(lp) or ""
                if not target:
                    continue
                if os.path.isfile(target):
                    if target.lower().endswith(".lnk"):
                        _queue_lnk(target)
                    else:
                        _add_file(target)
                elif os.path.isdir(target):
                    tk = os.path.normcase(os.path.realpath(target))
                    if tk not in visited_dirs:
                        pending_dirs.append(target)
        else:
            pending_lnks.clear()

    found.sort(key=natural_key)
    return found


def parse_rate(s) -> float:
    try:
        if not s or s in ("0/0", "N/A"):
            return 0.0
        if "/" in str(s):
            a, b = str(s).split("/", 1)
            a, b = float(a), float(b)
            return a / b if b else 0.0
        return float(s)
    except Exception:
        return 0.0


def probe_media(path: str) -> dict:
    ffprobe = find_bin("ffprobe")
    r = subprocess.run(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
        capture_output=True, timeout=180,
    )
    text = r.stdout.decode("utf-8", "replace").strip()
    if not text:
        err = r.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError("ffprobe failed: " + (err[-1] if err else f"rc={r.returncode}"))
    j = json.loads(text)
    fmt = j.get("format") or {}
    streams = j.get("streams") or []
    video = None
    audio = None
    for s in streams:
        ctype = s.get("codec_type")
        if ctype == "video" and video is None:
            if not (s.get("disposition") or {}).get("attached_pic"):
                video = s
        elif ctype == "audio" and audio is None:
            audio = s
    duration = 0.0
    try:
        duration = float(fmt.get("duration") or 0)
    except Exception:
        pass
    fmt_name = str(fmt.get("format_name", "") or "").lower()
    try:
        start_time = float(fmt.get("start_time") or 0)
    except Exception:
        start_time = 0.0
    # Matroska/WebM report duration as end PTS including positive start_time.
    if ("matroska" in fmt_name or "webm" in fmt_name) and start_time > 0.05 and duration > start_time:
        duration -= start_time
    if duration <= 0:
        for s in (video, audio):
            if s and s.get("duration"):
                try:
                    duration = float(s["duration"])
                    break
                except Exception:
                    pass
    audio_bitrate = 0
    if audio:
        try:
            audio_bitrate = int(float(audio.get("bit_rate") or 0))
        except Exception:
            audio_bitrate = 0
    if not audio_bitrate:
        try:
            fmt_br = int(float(fmt.get("bit_rate") or 0))
            vid_br = 0
            if video:
                try:
                    vid_br = int(float(video.get("bit_rate") or 0))
                except Exception:
                    vid_br = 0
            audio_bitrate = max(0, fmt_br - vid_br) if fmt_br else 0
        except Exception:
            audio_bitrate = 0
    return {
        "duration": duration,
        "size": os.path.getsize(path),
        "format": fmt.get("format_name", ""),
        "has_video": video is not None,
        "has_audio": audio is not None,
        "video_codec": (video or {}).get("codec_name", "") or "",
        "audio_codec": (audio or {}).get("codec_name", "") or "",
        "width": int((video or {}).get("width") or 0),
        "height": int((video or {}).get("height") or 0),
        "fps": round(parse_rate((video or {}).get("avg_frame_rate") or (video or {}).get("r_frame_rate")), 3),
        "audio_bitrate": audio_bitrate,
        "audio_channels": int((audio or {}).get("channels") or 0),
        "audio_sample_rate": int(float((audio or {}).get("sample_rate") or 0)),
    }


# ----------------------------------------------------------------------------
# Audio analysis (Silero VAD via ONNX Runtime)
# ----------------------------------------------------------------------------

_SESSION = None


def get_session():
    global _SESSION
    if _SESSION is None:
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = 1
        so.inter_op_num_threads = 1
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.log_severity_level = 3
        _SESSION = ort.InferenceSession(
            str(MODEL_PATH), sess_options=so, providers=["CPUExecutionProvider"]
        )
    return _SESSION


def merge_and_pad(runs, close_gap: float, pad: float, limit: float):
    """Merge speech runs closer than close_gap, then pad each side by pad (clamped)."""
    if not runs:
        return []
    merged = [[max(0.0, runs[0][0]), min(limit, runs[0][1])]]
    for s, e in runs[1:]:
        if s - merged[-1][1] < close_gap:
            merged[-1][1] = max(merged[-1][1], min(limit, e))
        else:
            merged.append([max(0.0, s), min(limit, e)])
    out = []
    for s, e in merged:
        s = max(0.0, s - pad)
        e = min(limit, e + pad)
        if e <= s:
            continue
        if out and s <= out[-1][1] + 1e-9:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def analyze_audio(path: str, threshold: float, dead_db: float, timeline_hint: float) -> dict:
    """Decode audio to 16 kHz mono and run Silero VAD window by window."""
    import numpy as np

    if not MODEL_PATH.is_file():
        raise RuntimeError(f"Silero VAD model not found: {MODEL_PATH}")

    sess = get_session()
    ffmpeg = find_bin("ffmpeg")
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", path,
        "-vn", "-map", "0:a:0", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-",
    ]
    err_file = tempfile.TemporaryFile()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err_file)

    state = np.zeros((2, 1, 128), dtype=np.float32)
    sr_arr = np.array(SR, dtype=np.int64)
    probs_parts = []
    db_parts = []
    pending = bytearray()
    total_samples = 0
    win_bytes = WIN * 2
    # Reused input buffer (64-sample context + 512-sample window) to avoid per-window allocations.
    inp = np.zeros((1, 64 + WIN), dtype=np.float32)
    has_ctx = False  # whether inp[:64] holds the context of the previous model window

    def run_windows(ws):
        nonlocal state, has_ctx
        power = np.einsum("ij,ij->i", ws, ws) / WIN
        db = 10.0 * np.log10(power + 1e-12)
        np.clip(db, -120.0, 0.0, out=db)
        k = ws.shape[0]
        pr = np.zeros(k, dtype=np.float32)
        for j in range(k):
            if db[j] < dead_db:
                # Digital silence: no speech possible; reset the model state.
                state[:] = 0.0
                has_ctx = False
                continue
            w = ws[j]
            if has_ctx:
                inp[0, 64:] = w
                out, state = sess.run(None, {"input": inp, "state": state, "sr": sr_arr})
                pr[j] = out[0, 0]
                inp[0, :64] = inp[0, -64:]
            else:
                first = w[None, :].astype(np.float32, copy=False)
                out, state = sess.run(None, {"input": first, "state": state, "sr": sr_arr})
                pr[j] = out[0, 0]
                inp[0, :64] = first[0, -64:]
                has_ctx = True
        return pr, db.astype(np.float32)

    chunk_windows = 256
    chunk_bytes = win_bytes * chunk_windows
    try:
        while True:
            data = proc.stdout.read(chunk_bytes)
            if not data:
                break
            pending.extend(data)
            nw = len(pending) // win_bytes
            if nw:
                arr = np.frombuffer(bytes(pending[: nw * win_bytes]), dtype="<i2")
                del pending[: nw * win_bytes]
                ws = arr.astype(np.float32).reshape(nw, WIN) / 32768.0
                pr, db = run_windows(ws)
                probs_parts.append(pr)
                db_parts.append(db)
                total_samples += nw * WIN
        if len(pending) >= 2:
            arr = np.frombuffer(bytes(pending), dtype="<i2")
            n = len(arr)
            w = np.zeros(WIN, dtype=np.float32)
            w[:n] = arr.astype(np.float32) / 32768.0
            pr, db = run_windows(w[None, :])
            probs_parts.append(pr)
            db_parts.append(db)
            total_samples += n
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        rc = proc.wait()
        err_file.seek(0)
        err_text = err_file.read().decode("utf-8", "replace").strip()
        err_file.close()

    if rc != 0:
        tail = err_text.splitlines()[-1] if err_text else "no stderr"
        raise RuntimeError(f"ffmpeg audio decode failed (rc={rc}): {tail}")
    if total_samples == 0 or not probs_parts:
        raise RuntimeError(f"ffmpeg produced no audio samples (rc={rc})")

    probs = np.concatenate(probs_parts)
    rms_db = np.concatenate(db_parts)
    decoded_dur = total_samples / SR
    timeline = max(decoded_dur, float(timeline_hint or 0.0))

    speech = probs >= threshold
    flags = np.empty(len(speech) + 2, dtype=np.int8)
    flags[0] = 0
    flags[1:-1] = speech
    flags[-1] = 0
    d = np.diff(flags)
    starts = np.flatnonzero(d == 1)
    ends = np.flatnonzero(d == -1)
    runs = []
    for s, e in zip(starts, ends):
        t0 = float(s) * WIN_T
        t1 = min(float(e) * WIN_T, decoded_dur)
        if t1 > t0:
            runs.append((t0, t1))

    speech_intervals = merge_and_pad(runs, CLOSE_GAP, VAD_PAD, decoded_dur)

    # Gaps between speech intervals + energy stats of each gap
    gaps = []
    t = 0.0
    bounds = list(speech_intervals) + [(timeline, timeline)]
    n_win = len(rms_db)
    for s, e in bounds:
        s_c = min(max(float(s), 0.0), timeline)
        if s_c - t > 0.03:
            i0 = max(0, int(round(t / WIN_T)))
            i1 = min(n_win, int(round(s_c / WIN_T)))
            mean_db = peak_db = None
            if i1 > i0:
                seg = rms_db[i0:i1]
                mean_db = round(float(seg.mean()), 1)
                peak_db = round(float(seg.max()), 1)
            elif 0 <= i0 < n_win:
                mean_db = peak_db = round(float(rms_db[i0]), 1)
            gaps.append([
                round(t, 3), round(s_c, 3),
                None if mean_db is None else round(float(mean_db), 1),
                None if peak_db is None else round(float(peak_db), 1),
            ])
        t = max(t, min(float(e), timeline))

    speech_seconds = sum(max(0.0, e - s) for s, e in speech_intervals)
    noise_floor_db = round(float(np.percentile(rms_db, 10)), 1)
    dead_pct = round(100.0 * float(np.mean(rms_db < dead_db)), 1)

    return {
        "speech_intervals": [[round(s, 3), round(e, 3)] for s, e in speech_intervals],
        "gaps": gaps,
        "speech_seconds": round(speech_seconds, 2),
        "noise_floor_db": noise_floor_db,
        "dead_pct": dead_pct,
        "decoded_audio_duration": round(decoded_dur, 3),
        "duration": round(timeline, 3),
        "timeline_extended_by_probe": bool(timeline > decoded_dur + 0.25),
    }


def analyze_file(path: str, cfg: dict) -> dict:
    t0 = time.time()
    try:
        st = os.stat(path)
        info = probe_media(path)
        if not info["has_audio"]:
            return {"ok": False, "path": os.path.abspath(path), "error": "no audio stream",
                    "elapsed": round(time.time() - t0, 1)}
        threshold = float(cfg.get("threshold", DEFAULT_THRESHOLD))
        res = analyze_audio(path, threshold, DEAD_DB, info["duration"])
        entry = {
            "v": CACHE_VERSION,
            "ok": True,
            "key": cache_key(path),
            "path": os.path.abspath(path),
            "size": st.st_size,
            "mtime": round(st.st_mtime, 3),
            "analyzed_at": now_iso(),
            "elapsed_sec": round(time.time() - t0, 1),
            "params": {
                "threshold": threshold,
                "dead_db": DEAD_DB,
                "close_gap": CLOSE_GAP,
                "vad_pad": VAD_PAD,
                "sr": SR,
                "win": WIN,
                "cache_version": CACHE_VERSION,
            },
            "duration": res["duration"],
            "decoded_audio_duration": res["decoded_audio_duration"],
            "has_video": bool(info["has_video"]),
            "has_audio": True,
            "video_codec": info["video_codec"],
            "audio_codec": info["audio_codec"],
            "width": info["width"],
            "height": info["height"],
            "fps": info["fps"],
            "audio_bitrate": info["audio_bitrate"],
            "audio_channels": info["audio_channels"],
            "audio_sample_rate": info["audio_sample_rate"],
            "speech_intervals": res["speech_intervals"],
            "speech_seconds": res["speech_seconds"],
            "gaps": res["gaps"],
            "noise_floor_db": res["noise_floor_db"],
            "dead_pct": res["dead_pct"],
        }
        return entry
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "path": os.path.abspath(path),
                "error": f"{type(exc).__name__}: {exc}", "elapsed": round(time.time() - t0, 1)}


_WORKER_CFG: dict = {}


def _init_worker(cfg: dict) -> None:
    global _WORKER_CFG
    _WORKER_CFG = dict(cfg)
    # Workers (and the ffmpeg children they spawn) inherit below-normal priority.
    lower_process_priority()


def _worker_analyze(path: str) -> dict:
    return analyze_file(path, _WORKER_CFG)


# ----------------------------------------------------------------------------
# Plans (what counts as a long silence and what gets cut)
# ----------------------------------------------------------------------------

def build_plan(entry: dict, min_silence: float, pad: float, max_gap_peak_db=None) -> dict:
    duration = float(entry.get("duration") or 0.0)
    speech = entry.get("speech_intervals") or []
    gaps_in = entry.get("gaps") or []
    notes = []
    for g in gaps_in:
        try:
            g0, g1, mean_db, peak_db = (list(g) + [None, None])[:4]
            g0 = float(g0)
            g1 = float(g1)
        except Exception:
            continue
        length = g1 - g0
        if length + 1e-6 < min_silence:
            continue
        c0 = 0.0 if g0 <= 1e-6 else g0 + pad
        c1 = duration if g1 >= duration - 1e-6 else g1 - pad
        c0 = min(max(c0, 0.0), duration)
        c1 = min(max(c1, 0.0), duration)
        cut_len = max(0.0, c1 - c0)
        protected = bool(
            max_gap_peak_db is not None and peak_db is not None and float(peak_db) > float(max_gap_peak_db)
        )
        do_cut = (cut_len >= 0.2) and not protected
        notes.append({
            "start": round(g0, 3),
            "end": round(g1, 3),
            "length": round(length, 3),
            "mean_db": None if mean_db is None else round(float(mean_db), 1),
            "peak_db": None if peak_db is None else round(float(peak_db), 1),
            "cut_start": round(c0, 3),
            "cut_end": round(c1, 3),
            "cut_length": round(cut_len, 3),
            "cut": bool(do_cut),
            "protected": protected,
        })

    speech_seconds = sum(max(0.0, float(e) - float(s)) for s, e in speech)
    no_speech = (not speech) or speech_seconds < 0.05
    if no_speech:
        for n in notes:
            n["cut"] = False
            n["protected"] = False
        cuts = []
        status = "no_speech"
    else:
        cuts = [[n["cut_start"], n["cut_end"]] for n in notes if n["cut"]]
        status = "ok" if cuts else "no_silence"

    cut_s = sum(c1 - c0 for c0, c1 in cuts)
    return {
        "status": status,
        "duration": round(duration, 3),
        "notes": notes,
        "cuts": cuts,
        "cut_seconds": round(cut_s, 3),
        "keep_seconds": round(max(0.0, duration - cut_s), 3),
        "speech_seconds": round(speech_seconds, 2),
        "cut_pct": round(100.0 * cut_s / duration, 2) if duration > 0 else 0.0,
        "gaps_count": len(notes),
    }


def keep_segments(duration: float, cuts: list[list[float]]) -> list[tuple[float, float]]:
    segs = []
    t = 0.0
    for c0, c1 in sorted(cuts):
        c0 = max(0.0, float(c0))
        c1 = min(float(duration), float(c1))
        if c1 <= c0:
            continue
        if c0 - t > 0.04:
            segs.append((round(t, 3), round(c0, 3)))
        t = max(t, c1)
    if duration - t > 0.04:
        segs.append((round(t, 3), round(duration, 3)))
    return segs
