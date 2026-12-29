#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP stdio server for meeting-silence-tool.

Exposes the CLI and core helpers to AI agents without duplicating VAD or
cutting logic. All mutating CLI commands run in a subprocess with captured
output and DEVNULL stdin so they never interfere with the MCP stdio channel.

Run directly (stdio transport):
    python mcp_server.py
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import st_core  # noqa: E402
import st_cut  # noqa: E402
from silence_tool import parse_seconds  # noqa: E402
from st_i18n import DEFAULT_LANG, SUPPORTED_LANGS  # noqa: E402

SCRIPT = APP_DIR / "silence_tool.py"

mcp = FastMCP(
    name="meeting-silence-tool",
    instructions=(
        "Detect and remove long no-speech sections in local meeting recordings "
        "(audio and video) using offline Silero VAD and ffmpeg.\n"
        "Recommended workflow:\n"
        "1. Call get_status to verify ffmpeg, ffprobe, and the VAD model.\n"
        "2. Call discover_media or scan_media on the target folders/files.\n"
        "3. Call list_results and get_file_gaps to inspect 1-based gap indices.\n"
        "4. Always preview first: preview_cut (batch) or cut_gaps(dry_run=True) (single file).\n"
        "5. Execute only when intended: cut_silence(confirm=True) or cut_gaps(dry_run=False).\n"
        "Single-file cut_gaps supports optional ranges overrides (e.g. {\"1\": \"01:50:00-02:09:00\"}), "
        "keeps the untouched original as <stem> - old.<ext> ( - old2, ...), "
        "and sets title metadata to the filename stem while preserving artist/contributors and other tags. "
        "Cross-process file locks coordinate concurrent MCP/CLI/GUI writes safely."
    ),
)


def _run_cli(args: list[str], timeout: int = 14400) -> dict[str, Any]:
    """Run silence_tool.py with isolated stdio so MCP JSON-RPC framing stays intact."""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-u", str(SCRIPT), *args],
        cwd=str(APP_DIR),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    return {
        "exit_code": proc.returncode,
        "ok": proc.returncode == 0,
        "stdout": out[-6000:] if len(out) > 6000 else out,
        "stderr": err[-3000:] if len(err) > 3000 else err,
    }


def _report_path(name: str) -> Path:
    return st_core.REPORTS_DIR / name


def _load_report() -> dict[str, Any] | None:
    p = _report_path("report.json")
    data = st_core.read_json(p) if p.is_file() else None
    return data if isinstance(data, dict) else None


def _default_min_and_pad(
    min_silence: str | None, pad: str | None, max_gap_peak_db: float | None
) -> tuple[float, float, float | None]:
    """Resolve optional cut/gap params from report.json, falling back to core defaults."""
    params = (_load_report() or {}).get("params") or {}
    min_s = parse_seconds(min_silence) if min_silence is not None else float(
        params.get("min_silence", st_core.DEFAULT_MIN_SILENCE)
    )
    pad_s = parse_seconds(pad) if pad is not None else float(
        params.get("pad", st_core.DEFAULT_PAD)
    )
    peak = max_gap_peak_db if max_gap_peak_db is not None else params.get("max_gap_peak_db")
    return min_s, pad_s, (None if peak is None else float(peak))


def _is_under(path: str, folder: str) -> bool:
    p = os.path.normcase(os.path.normpath(os.path.abspath(path)))
    f = os.path.normcase(os.path.normpath(os.path.abspath(folder)))
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


def _read_cut_plan(limit: int = 100) -> list[dict[str, Any]]:
    plan_csv = _report_path("cut_plan.csv")
    if not plan_csv.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with open(plan_csv, "r", encoding="utf-8-sig", newline="") as fh:
        for i, row in enumerate(csv.DictReader(fh)):
            if limit > 0 and i >= limit:
                break
            rows.append(dict(row))
    return rows


def _tail_lines(path: Path, limit: int) -> list[str]:
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[-max(1, limit):]


def _append_common_args(
    cmd: list[str],
    min_silence: str,
    pad: str,
    max_gap_peak_db: float | None,
    lang: str,
) -> None:
    # Validate duration syntax early before spawning the subprocess.
    min_s = parse_seconds(min_silence)
    pad_s = parse_seconds(pad)
    cmd += ["--min-silence", f"{min_s:g}", "--pad", f"{pad_s:g}", "--lang", lang]
    if max_gap_peak_db is not None:
        cmd += ["--max-gap-peak-db", f"{float(max_gap_peak_db):g}"]


@mcp.tool()
def get_status(check_nvenc: bool = False) -> dict[str, Any]:
    """Return environment readiness, system resources, defaults, and report summary.

    Set check_nvenc=True to actively probe GPU encoding support (takes ~1.5 s).
    """
    bins: dict[str, str | None] = {}
    for name in ("ffmpeg", "ffprobe"):
        try:
            bins[name] = st_core.find_bin(name)
        except RuntimeError:
            bins[name] = None
    ram_total, ram_avail = st_core.memory_status_mb()
    report = _load_report()
    cache_files = list(st_core.CACHE_DIR.glob("*.json")) if st_core.CACHE_DIR.is_dir() else []
    errors = st_core.read_json(st_core.SCAN_ERRORS_FILE, {}) or {}
    return {
        "app_dir": str(APP_DIR),
        "model_exists": st_core.MODEL_PATH.is_file(),
        "ffmpeg": bins["ffmpeg"],
        "ffprobe": bins["ffprobe"],
        "nvenc_available": st_cut.nvenc_available() if (check_nvenc and bins["ffmpeg"]) else None,
        "physical_cores": st_core.physical_core_count(),
        "logical_cores": os.cpu_count() or 1,
        "ram_total_mb": round(ram_total, 1) if ram_total is not None else None,
        "ram_avail_mb": round(ram_avail, 1) if ram_avail is not None else None,
        "default_roots": list(st_core.DEFAULT_ROOTS),
        "defaults": {
            "min_silence_seconds": st_core.DEFAULT_MIN_SILENCE,
            "pad_seconds": st_core.DEFAULT_PAD,
            "vad_threshold": st_core.DEFAULT_THRESHOLD,
            "lang": DEFAULT_LANG,
        },
        "supported_langs": list(SUPPORTED_LANGS),
        "cached_files": len(cache_files),
        "scan_errors": len(errors),
        "report_exists": report is not None,
        "report_summary": report.get("summary") if report else None,
        "report_params": report.get("params") if report else None,
        "reports_dir": str(st_core.REPORTS_DIR),
    }


@mcp.tool()
def discover_media(
    paths: list[str] | None = None,
    limit: int = 200,
    follow_shortcuts: bool = True,
) -> dict[str, Any]:
    """List scannable media files in the given folders/files (or MEETING_SILENCE_ROOTS).

    Read-only. Shows whether each file already has a valid cache entry at the
    default VAD threshold. Follows Windows .lnk shortcuts by default.
    """
    roots = list(paths) if paths else list(st_core.DEFAULT_ROOTS)
    if not roots:
        return {
            "ok": False,
            "error": "No input paths provided and MEETING_SILENCE_ROOTS is not set.",
            "files": [],
        }
    files = st_core.discover(roots, follow_shortcuts=follow_shortcuts)
    items: list[dict[str, Any]] = []
    total_bytes = 0
    cached_count = 0
    max_items = max(0, int(limit))
    for p in files:
        try:
            st = os.stat(p)
        except OSError:
            continue
        total_bytes += st.st_size
        is_cached = st_core.cache_valid(
            st_core.load_cache_entry(p), p, st, st_core.DEFAULT_THRESHOLD
        )
        if is_cached:
            cached_count += 1
        if max_items == 0 or len(items) < max_items:
            items.append({
                "path": p,
                "size_bytes": st.st_size,
                "cached": is_cached,
            })
    return {
        "ok": True,
        "roots": roots,
        "total_files": len(files),
        "total_bytes": total_bytes,
        "cached_count": cached_count,
        "pending_count": len(files) - cached_count,
        "truncated": max_items > 0 and len(files) > max_items,
        "files": items,
    }


@mcp.tool()
def scan_media(
    paths: list[str] | None = None,
    min_silence: str = "5m",
    pad: str = "0.4",
    threshold: float = 0.5,
    max_gap_peak_db: float | None = None,
    workers: int = 0,
    force: bool = False,
    follow_shortcuts: bool = True,
    lang: Literal["en", "fa", "ar"] = "en",
) -> dict[str, Any]:
    """Run Silero VAD analysis on folders/files, update cache, and rebuild reports.

    Uses automatic worker sizing when workers=0 (physical CPU cores capped by free RAM).
    Already-cached files are skipped unless force=True. Follows Windows .lnk
    shortcuts by default. Durations accept seconds ("300") or suffixes ("5m", "30m", "0.4s", "400ms").
    """
    if not (0.0 < float(threshold) < 1.0):
        raise ValueError("threshold must be between 0 and 1 (exclusive)")
    if int(workers) < 0:
        raise ValueError("workers must be >= 0 (0 = auto)")
    cmd = [
        "scan",
        "--threshold", f"{float(threshold):g}",
        "--workers", str(int(workers)),
    ]
    if force:
        cmd.append("--force")
    if not follow_shortcuts:
        cmd.append("--no-shortcuts")
    _append_common_args(cmd, min_silence, pad, max_gap_peak_db, lang)
    if paths:
        cmd.extend(paths)
    res = _run_cli(cmd)
    report = _load_report()
    res["report_summary"] = report.get("summary") if report else None
    res["report_params"] = report.get("params") if report else None
    res["report_html"] = str(_report_path("report.html"))
    return res


@mcp.tool()
def rebuild_report(
    min_silence: str = "5m",
    pad: str = "0.4",
    max_gap_peak_db: float | None = None,
    lang: Literal["en", "fa", "ar"] = "en",
) -> dict[str, Any]:
    """Rebuild report.html, report.json, and CSV exports from the existing cache.

    Fast (no audio decoding or VAD re-run).
    """
    cmd = ["report"]
    _append_common_args(cmd, min_silence, pad, max_gap_peak_db, lang)
    res = _run_cli(cmd, timeout=300)
    report = _load_report()
    res["report_summary"] = report.get("summary") if report else None
    res["report_params"] = report.get("params") if report else None
    res["outputs"] = {
        "html": str(_report_path("report.html")),
        "json": str(_report_path("report.json")),
        "summary_csv": str(_report_path("silence_summary.csv")),
        "intervals_csv": str(_report_path("silence_intervals.csv")),
    }
    return res


@mcp.tool()
def list_results(
    folder: str | None = None,
    status: Literal["all", "ok", "no_silence", "no_speech"] = "all",
    search: str | None = None,
    include_gaps: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Query analyzed files from reports/report.json with optional filtering and pagination.

    status='ok' returns only files with cuttable silence gaps. Set include_gaps=True
    to attach each gap's 1-based index (matching cut_gaps).
    """
    report = _load_report()
    if report is None:
        return {
            "ok": False,
            "error": "No report.json found. Run scan_media or rebuild_report first.",
            "files": [],
        }
    files = list(report.get("files") or [])
    if folder:
        files = [f for f in files if _is_under(str(f.get("path", "")), folder)]
    if status != "all":
        files = [f for f in files if f.get("status") == status]
    if search:
        needle = search.strip().lower()
        files = [f for f in files if needle in str(f.get("path", "")).lower()]

    total = len(files)
    start = max(0, int(offset))
    end = start + max(1, int(limit)) if int(limit) > 0 else total
    out_files: list[dict[str, Any]] = []
    for f in files[start:end]:
        notes = list(f.get("notes") or [])
        item: dict[str, Any] = {
            "path": f.get("path"),
            "status": f.get("status"),
            "duration": f.get("duration"),
            "cut_seconds": f.get("cut_seconds"),
            "keep_seconds": f.get("keep_seconds"),
            "cut_pct": f.get("cut_pct"),
            "gaps_count": len(notes),
            "has_video": f.get("has_video"),
            "size": f.get("size"),
        }
        if include_gaps:
            item["gaps"] = [
                {
                    "index": idx,
                    "start": n.get("start"),
                    "end": n.get("end"),
                    "start_hms": st_core.fmt_clock(float(n.get("start", 0.0))),
                    "end_hms": st_core.fmt_clock(float(n.get("end", 0.0))),
                    "length": n.get("length"),
                    "peak_db": n.get("peak_db"),
                    "cut_start": n.get("cut_start"),
                    "cut_end": n.get("cut_end"),
                    "cut_length": n.get("cut_length"),
                    "cut": bool(n.get("cut")),
                    "protected": bool(n.get("protected")),
                }
                for idx, n in enumerate(notes, 1)
            ]
        out_files.append(item)
    return {
        "ok": True,
        "generated_at": report.get("generated_at"),
        "params": report.get("params"),
        "summary": report.get("summary"),
        "total_matching": total,
        "offset": start,
        "returned": len(out_files),
        "files": out_files,
    }


@mcp.tool()
def get_file_gaps(
    path: str,
    min_silence: str | None = None,
    pad: str | None = None,
    max_gap_peak_db: float | None = None,
) -> dict[str, Any]:
    """Inspect a single scanned file's silence gaps with 1-based indices for cut_gaps.

    Read-only. Defaults min_silence, pad, and max_gap_peak_db to report.json's
    current parameters so gap numbers match the report and GUI.
    """
    ap = os.path.abspath(path)
    entry = st_core.load_cache_entry(ap)
    if not isinstance(entry, dict) or not entry.get("ok"):
        return {
            "ok": False,
            "path": ap,
            "error": "No cached scan result for this file. Run scan_media first.",
        }
    thr = float((entry.get("params") or {}).get("threshold", st_core.DEFAULT_THRESHOLD))
    cache_fresh = False
    file_exists = os.path.isfile(ap)
    if file_exists:
        cache_fresh = st_core.cache_valid(entry, ap, os.stat(ap), thr)
    min_s, pad_s, peak_db = _default_min_and_pad(min_silence, pad, max_gap_peak_db)
    plan = st_core.build_plan(entry, min_s, pad_s, peak_db)
    gaps = [
        {
            "index": idx,
            "start": n["start"],
            "end": n["end"],
            "start_hms": st_core.fmt_clock(n["start"]),
            "end_hms": st_core.fmt_clock(n["end"]),
            "length": n["length"],
            "mean_db": n["mean_db"],
            "peak_db": n["peak_db"],
            "cut_start": n["cut_start"],
            "cut_end": n["cut_end"],
            "cut_length": n["cut_length"],
            "cut": n["cut"],
            "protected": n["protected"],
        }
        for idx, n in enumerate(plan["notes"], 1)
    ]
    return {
        "ok": True,
        "path": ap,
        "file_exists": file_exists,
        "cache_fresh": cache_fresh,
        "params": {
            "min_silence_seconds": min_s,
            "pad_seconds": pad_s,
            "max_gap_peak_db": peak_db,
            "vad_threshold": thr,
        },
        "media": {
            "duration": entry.get("duration"),
            "size": entry.get("size"),
            "has_video": entry.get("has_video"),
            "video_codec": entry.get("video_codec"),
            "audio_codec": entry.get("audio_codec"),
            "width": entry.get("width"),
            "height": entry.get("height"),
            "fps": entry.get("fps"),
            "speech_seconds": entry.get("speech_seconds"),
            "noise_floor_db": entry.get("noise_floor_db"),
        },
        "status": plan["status"],
        "cut_seconds": plan["cut_seconds"],
        "keep_seconds": plan["keep_seconds"],
        "cut_pct": plan["cut_pct"],
        "gaps": gaps,
    }


def _build_cut_cmd(
    *,
    in_place: bool,
    out_dir: str | None,
    dry_run: bool,
    mode: str,
    encoder: str,
    quality: int,
    only: list[str] | None,
    limit: int,
    overwrite: bool,
    workers: int,
    min_silence: str,
    pad: str,
    max_gap_peak_db: float | None,
    lang: str,
) -> list[str]:
    if in_place and out_dir:
        raise ValueError("Specify either in_place=True or out_dir, not both.")
    if int(limit) < 0:
        raise ValueError("limit must be >= 0")
    if int(workers) < 0:
        raise ValueError("workers must be >= 0 (0 = auto)")
    if not (1 <= int(quality) <= 51):
        raise ValueError("quality must be between 1 and 51")
    cmd = ["cut", "--mode", mode, "--encoder", encoder, "--quality", str(int(quality)),
           "--workers", str(int(workers))]
    if in_place:
        cmd.append("--in-place")
    elif out_dir:
        cmd += ["--out", out_dir]
    if dry_run:
        cmd.append("--dry-run")
    if overwrite:
        cmd.append("--overwrite")
    if int(limit) > 0:
        cmd += ["--limit", str(int(limit))]
    for s in (only or []):
        cmd += ["--only", s]
    _append_common_args(cmd, min_silence, pad, max_gap_peak_db, lang)
    return cmd


@mcp.tool()
def preview_cut(
    in_place: bool = False,
    out_dir: str | None = None,
    mode: Literal["smart", "exact"] = "smart",
    only: list[str] | None = None,
    limit: int = 0,
    overwrite: bool = False,
    min_silence: str = "5m",
    pad: str = "0.4",
    max_gap_peak_db: float | None = None,
    lang: Literal["en", "fa", "ar"] = "en",
) -> dict[str, Any]:
    """Dry-run preview of batch silence cutting (never modifies media files).

    Writes reports/cut_plan.csv and returns the planned files, durations, and
    disk-space summary.
    """
    cmd = _build_cut_cmd(
        in_place=in_place, out_dir=out_dir, dry_run=True, mode=mode,
        encoder="auto", quality=21, only=only, limit=limit, overwrite=overwrite,
        workers=0, min_silence=min_silence, pad=pad,
        max_gap_peak_db=max_gap_peak_db, lang=lang,
    )
    res = _run_cli(cmd, timeout=300)
    res["dry_run"] = True
    res["plan_csv"] = str(_report_path("cut_plan.csv"))
    res["plan_rows"] = _read_cut_plan(limit=100) if res["ok"] else []
    return res


@mcp.tool()
def cut_silence(
    in_place: bool = False,
    out_dir: str | None = None,
    mode: Literal["smart", "exact"] = "smart",
    encoder: Literal["auto", "nvenc", "x264"] = "auto",
    quality: int = 21,
    only: list[str] | None = None,
    limit: int = 0,
    overwrite: bool = False,
    workers: int = 0,
    min_silence: str = "5m",
    pad: str = "0.4",
    max_gap_peak_db: float | None = None,
    lang: Literal["en", "fa", "ar"] = "en",
    confirm: bool = False,
) -> dict[str, Any]:
    """Batch-remove long silence gaps from cached files (in-place or into out_dir).

    Safety gate: confirm defaults to False, which runs a safe dry-run preview
    instead of modifying files. Pass confirm=True only after reviewing the plan.
    Uses workers=0 (auto): parallel audio up to physical cores, up to 2 NVENC
    exact jobs, and sequential smart copy / x264.
    """
    cmd = _build_cut_cmd(
        in_place=in_place, out_dir=out_dir, dry_run=(not confirm), mode=mode,
        encoder=encoder, quality=quality, only=only, limit=limit,
        overwrite=overwrite, workers=workers, min_silence=min_silence,
        pad=pad, max_gap_peak_db=max_gap_peak_db, lang=lang,
    )
    res = _run_cli(cmd, timeout=300 if not confirm else 28800)
    res["dry_run"] = not confirm
    if not confirm:
        res["note"] = "Preview only because confirm=False. Review plan_rows and call again with confirm=True to cut."
        res["plan_rows"] = _read_cut_plan(limit=100) if res["ok"] else []
    res["cut_log"] = str(_report_path("logs/cut_log.jsonl"))
    return res


@mcp.tool()
def cut_gaps(
    path: str,
    gaps: list[int],
    ranges: dict[str, str] | None = None,
    mode: Literal["smart", "exact"] = "smart",
    encoder: Literal["auto", "nvenc", "x264"] = "auto",
    quality: int = 21,
    min_silence: str | None = None,
    pad: str | None = None,
    max_gap_peak_db: float | None = None,
    no_rescan: bool = False,
    delete_old: bool = False,
    lang: Literal["en", "fa", "ar"] = "en",
    dry_run: bool = True,
) -> dict[str, Any]:
    """Remove specific 1-based silence gaps from one scanned file (video or audio).

    Optionally pass ranges to override start/end bounds for selected gaps, e.g.
    {"1": "01:50:00-02:09:00"} (supports HH:MM:SS, MM:SS, or seconds; overrides
    allow shortening, lengthening, or cutting a formerly protected/too-short gap).
    Defaults to dry_run=True to show the planned duration and " - old" backup path
    without touching the file. Pass dry_run=False to execute: the untouched
    original is renamed to <stem> - old.<ext> ( - old2, ...) — or deleted right
    after verified install when delete_old=True — the new file keeps the
    original name with title set to the file stem (preserving original artist/contributors
    and other tags), and the updated file is re-analyzed unless no_rescan=True.
    """
    if not gaps or any(int(g) < 1 for g in gaps):
        raise ValueError("gaps must be a non-empty list of 1-based positive integers")
    if not (1 <= int(quality) <= 51):
        raise ValueError("quality must be between 1 and 51")
    picked_set = sorted(set(int(g) for g in gaps))
    range_parts: list[str] = []
    if ranges:
        for k, span in ranges.items():
            try:
                idx = int(str(k).strip())
            except ValueError as exc:
                raise ValueError(f"invalid gap key {k!r} in ranges") from exc
            if idx not in picked_set:
                raise ValueError(f"ranges includes unselected gap {idx}")
            span_s = str(span or "").strip()
            if "-" not in span_s:
                raise ValueError(f"invalid range {span!r} for gap {idx}; use START-END")
            range_parts.append(f"{idx}={span_s}")
    min_s, pad_s, peak_db = _default_min_and_pad(min_silence, pad, max_gap_peak_db)
    cmd = [
        "cut-gaps", os.path.abspath(path),
        "--gaps", ",".join(str(g) for g in picked_set),
        "--mode", mode,
        "--encoder", encoder,
        "--quality", str(int(quality)),
        "--min-silence", f"{min_s:g}",
        "--pad", f"{pad_s:g}",
        "--lang", lang,
    ]
    if range_parts:
        cmd += ["--ranges", ",".join(range_parts)]
    if peak_db is not None:
        cmd += ["--max-gap-peak-db", f"{peak_db:g}"]
    if dry_run:
        cmd.append("--dry-run")
    if no_rescan:
        cmd.append("--no-rescan")
    if delete_old:
        cmd.append("--delete-old")
    res = _run_cli(cmd, timeout=300 if dry_run else 14400)
    res["dry_run"] = dry_run
    res["params"] = {
        "min_silence_seconds": min_s,
        "pad_seconds": pad_s,
        "max_gap_peak_db": peak_db,
    }
    return res


@mcp.tool()
def get_logs(
    kind: Literal["cut_log", "cut_run", "scan", "errors"] = "cut_log",
    limit: int = 50,
) -> dict[str, Any]:
    """Read recent logs or scan errors from reports/.

    kind='cut_log' returns parsed JSON records from logs/cut_log.jsonl;
    'cut_run' and 'scan' return recent log lines; 'errors' returns scan_errors.json.
    """
    n = max(1, int(limit))
    if kind == "errors":
        errs = st_core.read_json(st_core.SCAN_ERRORS_FILE, {}) or {}
        items = [{"path": p, **(info or {})} for p, info in sorted(errs.items())]
        return {"kind": kind, "total": len(items), "entries": items[-n:]}
    if kind == "cut_log":
        raw = _tail_lines(st_core.LOGS_DIR / "cut_log.jsonl", n)
        entries: list[Any] = []
        for ln in raw:
            try:
                entries.append(json.loads(ln))
            except ValueError:
                entries.append({"raw": ln})
        return {"kind": kind, "returned": len(entries), "entries": entries}
    fname = "cut_run.log" if kind == "cut_run" else "scan.log"
    lines = _tail_lines(st_core.LOGS_DIR / fname, n)
    return {"kind": kind, "returned": len(lines), "lines": lines}


if __name__ == "__main__":
    mcp.run(transport="stdio")
