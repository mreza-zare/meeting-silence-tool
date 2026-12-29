#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
meeting-silence-tool
Detect long no-speech sections (default: 5 minutes or longer) in Google Meet
recordings with Silero VAD, write reports, and cut those sections out later.

Commands:
  scan      analyze media files, save cache, build reports
  report    rebuild reports from the existing cache
  cut       remove the long silent sections (in-place or into an output folder)
  cut-gaps  remove chosen gaps from one file, keep the old one as "<name> - old.<ext>", set title

Examples:
  python silence_tool.py scan
  python silence_tool.py report --min-silence 5m
  python silence_tool.py cut --dry-run
  python silence_tool.py cut --in-place --limit 2
  python silence_tool.py cut-gaps "D:\\Meetings\\clip.mp4" --gaps 1,3
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import os
import sys
import time
from collections import Counter

from st_core import (
    DEFAULT_MIN_SILENCE,
    DEFAULT_PAD,
    DEFAULT_ROOTS,
    DEFAULT_THRESHOLD,
    DEFAULT_WORKERS,
    MODEL_PATH,
    REPORTS_DIR,
    SCAN_ERRORS_FILE,
    _init_worker,
    _worker_analyze,
    append_log,
    cache_valid,
    discover,
    ensure_dirs,
    fmt_hms,
    load_all_cache,
    load_cache_entry,
    now_iso,
    plan_workers,
    prune_missing_cache,
    save_cache_entry,
    update_scan_errors,
)
from st_i18n import DEFAULT_LANG, SUPPORTED_LANGS


def parse_seconds(text) -> float:
    s = str(text).strip().lower()
    try:
        if s.endswith("ms"):
            return float(s[:-2]) / 1000.0
        if s.endswith("s"):
            return float(s[:-1])
        if s.endswith("m"):
            return float(s[:-1]) * 60.0
        if s.endswith("h"):
            return float(s[:-1]) * 3600.0
        return float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid duration {text!r}; use seconds (600) or a suffix (10m, 0.4s, 400ms)"
        )


def add_common(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--min-silence", type=parse_seconds, default=DEFAULT_MIN_SILENCE,
                    help="minimum no-speech gap to report/cut, e.g. 300, 5m, 30m (default: 300 = 5 minutes)")
    sp.add_argument("--pad", type=parse_seconds, default=DEFAULT_PAD,
                    help="seconds of audio kept around speech at each cut boundary (default: 0.4)")
    sp.add_argument("--max-gap-peak-db", type=float, default=None,
                    help="optional: do not cut gaps whose peak level is louder than this (dBFS), e.g. -20")
    sp.add_argument("--lang", choices=SUPPORTED_LANGS, default=DEFAULT_LANG,
                    help="HTML report language: en (default), fa, ar")


def cmd_scan(args) -> int:
    ensure_dirs()
    if not MODEL_PATH.is_file():
        print(f"ERROR: Silero VAD model not found: {MODEL_PATH}")
        return 2
    roots = list(args.paths)
    if args.paths_file:
        try:
            with open(args.paths_file, "r", encoding="utf-8-sig") as fh:
                roots += [ln.strip() for ln in fh if ln.strip()]
        except OSError as exc:
            print(f"ERROR: cannot read paths file: {exc}")
            return 2
    if not roots:
        roots = list(DEFAULT_ROOTS)
    if not roots:
        print("No input paths given. Pass one or more folders/files, e.g. "
              "`python silence_tool.py scan \"D:\\Meetings\"`, or set MEETING_SILENCE_ROOTS "
              "(folders separated by ';').")
        return 1
    files = discover(roots, follow_shortcuts=not getattr(args, "no_shortcuts", False))
    if not files:
        print("No media files found in the given paths.")
        return 1

    threshold = float(args.threshold)
    pending = []
    pending_sizes = {}
    pending_bytes = 0
    cached = 0
    total_bytes = 0
    for p in files:
        try:
            st = os.stat(p)
        except OSError:
            continue
        total_bytes += st.st_size
        if (not args.force) and cache_valid(load_cache_entry(p), p, st, threshold):
            cached += 1
        else:
            pending.append(p)
            pending_sizes[p] = st.st_size
            pending_bytes += st.st_size
    # Largest files first: keeps all workers busy and avoids a long tail on big recordings.
    pending.sort(key=lambda p: pending_sizes.get(p, 0), reverse=True)

    plan = plan_workers(len(pending), args.workers)
    workers = plan["workers"]
    mode = "manual" if plan["mode"] == "manual" else "auto"
    print(f"Discovered {len(files)} media files ({total_bytes / 1e9:.1f} GB).")
    print(f"Already analyzed: {cached} | To analyze: {len(pending)} | workers: {workers} ({mode})")
    if pending:
        bits = [f"{plan['physical']} physical cores ({plan['logical']} logical)"]
        if plan["ram_total_mb"]:
            bits.append(f"RAM {plan['ram_avail_mb'] / 1024:.1f} GB free of {plan['ram_total_mb'] / 1024:.1f} GB")
            if mode == "auto" and plan["mem_limit"] is not None and plan["mem_limit"] < plan["cpu_limit"]:
                bits.append(f"free RAM caps workers at {plan['mem_limit']}")
        bits.append("VAD on CPU, 1 thread per worker, below-normal priority")
        print("Resources: " + " | ".join(bits))
    print(f"Report params: min silence = {args.min_silence:g}s, pad = {args.pad:g}s, VAD threshold = {threshold:g}")
    sys.stdout.flush()

    resolved_ok: set[str] = set()
    new_errors: dict[str, dict] = {}
    t0 = time.time()
    last_report = t0
    if pending:
        cfg = {"threshold": threshold}
        total_pending = len(pending)
        done = 0
        done_bytes = 0
        ok = 0
        fail = 0
        interrupted = False
        ex = cf.ProcessPoolExecutor(max_workers=workers, initializer=_init_worker, initargs=(cfg,))
        try:
            futs = {ex.submit(_worker_analyze, p): p for p in pending}
            for fut in cf.as_completed(futs):
                p = futs[fut]
                try:
                    res = fut.result()
                except Exception as exc:  # noqa: BLE001
                    res = {"ok": False, "path": p, "elapsed": 0,
                           "error": f"worker crashed: {type(exc).__name__}: {exc}"}
                done += 1
                done_bytes += pending_sizes.get(p, 0)
                if res.get("ok"):
                    ok += 1
                    save_cache_entry(res)
                    ap = os.path.abspath(p)
                    resolved_ok.add(ap)
                    new_errors.pop(ap, None)
                    gaps = [g for g in res.get("gaps", []) if (float(g[1]) - float(g[0])) >= args.min_silence - 1e-6]
                    gaps_s = sum(float(g[1]) - float(g[0]) for g in gaps)
                    eta = (time.time() - t0) / max(done_bytes, 1) * max(pending_bytes - done_bytes, 0)
                    print(f"[{done}/{total_pending}] OK {res['elapsed_sec']:.1f}s | dur {fmt_hms(res['duration'])} | "
                          f"gaps>={args.min_silence:g}s: {len(gaps)} ({fmt_hms(gaps_s)}) | ETA {fmt_hms(eta)} | {p}")
                    append_log("scan.log", f"[{done}/{total_pending}] OK {res['elapsed_sec']:.1f}s "
                                           f"dur={res['duration']:.2f} gaps={len(gaps)} silence={gaps_s:.1f} {p}")
                else:
                    fail += 1
                    ap = os.path.abspath(p)
                    resolved_ok.discard(ap)
                    new_errors[ap] = {"error": res.get("error", "unknown error"), "at": now_iso()}
                    print(f"[{done}/{total_pending}] FAIL {res.get('elapsed', 0):.1f}s | {res.get('error')} | {p}")
                    append_log("scan.log", f"[{done}/{total_pending}] FAIL {p}: {res.get('error')}")
                if done == total_pending or (time.time() - last_report) >= 30.0:
                    update_scan_errors(resolved_ok, new_errors)
                    try:
                        from st_report import generate_report
                        generate_report(args.min_silence, args.pad, args.max_gap_peak_db, threshold, lang=args.lang)
                        last_report = time.time()
                    except Exception as exc:  # noqa: BLE001
                        print(f"[warn] report rebuild failed: {exc}")
                sys.stdout.flush()
        except KeyboardInterrupt:
            interrupted = True
            print("\nInterrupted. Partial results are saved; run the same command again to resume.")
            ex.shutdown(wait=False, cancel_futures=True)
        finally:
            if not interrupted:
                ex.shutdown(wait=True)
        update_scan_errors(resolved_ok, new_errors)
        print(f"Analysis done in {fmt_hms(time.time() - t0)}: {ok} analyzed, {fail} failed, {cached} cached.")
    else:
        print("Nothing new to analyze.")

    from st_report import generate_report
    stats = generate_report(args.min_silence, args.pad, args.max_gap_peak_db, threshold, lang=args.lang)
    print(f"Report: {REPORTS_DIR / 'report.html'}")
    print(f"Files in report: {stats['total_files']} | total {stats['total_duration'] / 3600:.1f} h | "
          f"cuttable {stats['total_cut'] / 3600:.1f} h ({stats['cut_pct']:.1f}%) in {stats['files_ok']} files")
    if stats["errors"]:
        print(f"Files with errors: {stats['errors']} (see report / reports/scan_errors.json)")
    return 0


def cmd_report(args) -> int:
    ensure_dirs()
    from st_report import generate_report
    if getattr(args, "prune_missing", False):
        pruned = prune_missing_cache()
        print(f"Pruned missing cache entries: {pruned} (moved to reports/cache/cut_done)")
    entries = load_all_cache()
    missing = sum(1 for e in entries if e.get("path") and not os.path.isfile(str(e["path"])))
    if missing:
        print(f"[warn] {missing} cached file(s) are missing on disk; run 'report --prune-missing' to retire them.")
    thr = DEFAULT_THRESHOLD
    if entries:
        thrs = [float((e.get("params") or {}).get("threshold", DEFAULT_THRESHOLD)) for e in entries]
        thr = Counter(thrs).most_common(1)[0][0]
    stats = generate_report(args.min_silence, args.pad, args.max_gap_peak_db, vad_threshold=thr, lang=args.lang)
    print(f"Report rebuilt: {REPORTS_DIR / 'report.html'}")
    print(f"Files: {stats['total_files']} | total {stats['total_duration'] / 3600:.1f} h | "
          f"cuttable {stats['total_cut'] / 3600:.1f} h ({stats['cut_pct']:.1f}%) in {stats['files_ok']} files | "
          f"min silence {args.min_silence:g}s, pad {args.pad:g}s")
    return 0


def cmd_cut(args) -> int:
    from st_cut import run_cut_command
    return run_cut_command(args)


def cmd_cut_gaps(args) -> int:
    from st_cut import run_cut_gaps_command
    return run_cut_gaps_command(args)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="silence_tool.py",
        description="Detect and remove long no-speech sections in meeting recordings.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("scan", help="analyze media files, save cache, build reports")
    sp.add_argument("paths", nargs="*", help="folders/files to scan (default: MEETING_SILENCE_ROOTS if set)")
    sp.add_argument("--paths-file", default=None,
                    help="read additional folders/files to scan from a UTF-8 text file (one path per line)")
    sp.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                    help="Silero VAD speech probability threshold (default 0.5)")
    sp.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                    help="parallel analysis processes; 0 (default) = auto: physical CPU cores, "
                         "capped by free RAM and number of pending files")
    sp.add_argument("--force", action="store_true", help="ignore cached results and analyze again")
    sp.add_argument("--no-shortcuts", action="store_true",
                    help="do not follow Windows .lnk shortcuts to files or folders")
    add_common(sp)
    sp.set_defaults(func=cmd_scan)

    rp = sub.add_parser("report", help="rebuild reports from cached analysis")
    rp.add_argument("--prune-missing", action="store_true",
                    help="move cache entries for missing files into reports/cache/cut_done before rebuilding")
    add_common(rp)
    rp.set_defaults(func=cmd_report)

    cp = sub.add_parser("cut", help="remove the long silent sections")
    cp.add_argument("--in-place", action="store_true", help="replace the original files (safe temp-file then rename)")
    cp.add_argument("--out", default=None, help="output folder (default: output/ next to the tool)")
    cp.add_argument("--dry-run", action="store_true", help="show the plan and disk usage without cutting")
    cp.add_argument("--only", action="append", default=[], help="only files whose path contains this text (repeatable)")
    cp.add_argument("--limit", type=int, default=0, help="process at most N files (for testing)")
    cp.add_argument("--mode", choices=["smart", "exact"], default="smart",
                    help="smart = lossless stream copy aligned to keyframes (default); exact = re-encode for exact cut points")
    cp.add_argument("--encoder", choices=["auto", "nvenc", "x264"], default="auto",
                    help="video encoder for exact mode / fallback (default: auto -> nvenc if available)")
    cp.add_argument("--quality", type=int, default=21,
                    help="x264 CRF / NVENC CQ, lower = better quality (default 21)")
    cp.add_argument("--overwrite", action="store_true", help="overwrite existing outputs in --out mode")
    cp.add_argument("--set-title", action="store_true",
                    help="set output title metadata to the filename stem (preserving artist/other tags)")
    cp.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                    help="parallel cut processes; 0 (default) = auto (parallel audio / up to 2 NVENC exact, "
                         "sequential smart copy / x264)")
    add_common(cp)
    cp.set_defaults(func=cmd_cut)

    gp = sub.add_parser(
        "cut-gaps",
        help="remove chosen gaps from one scanned file; keep the old file as '<name> - old.<ext>' and set title (preserve artist/other tags)")
    gp.add_argument("path", help="media file to edit (must already be scanned)")
    gp.add_argument("--gaps", required=True,
                    help="comma-separated 1-based gap numbers from the report, e.g. 1,3")
    gp.add_argument("--ranges", default=None,
                    help="optional manual start/end overrides for selected gaps: INDEX=START-END,... (HH:MM:SS, MM:SS, or seconds)")
    gp.add_argument("--dry-run", action="store_true", help="show what would be removed without touching the file")
    gp.add_argument("--no-rescan", action="store_true", help="do not re-analyze the new file after cutting")
    gp.add_argument("--no-report", action="store_true",
                    help="do not rebuild reports after cutting (useful when queuing multiple jobs)")
    gp.add_argument("--delete-old", action="store_true",
                    help="delete the '<name> - old.<ext>' backup immediately after the new file is verified and installed")
    gp.add_argument("--mode", choices=["smart", "exact"], default="smart",
                    help="smart = lossless stream copy aligned to keyframes (default); exact = re-encode for exact cut points")
    gp.add_argument("--encoder", choices=["auto", "nvenc", "x264"], default="auto",
                    help="video encoder for exact mode / fallback (default: auto -> nvenc if available)")
    gp.add_argument("--quality", type=int, default=21,
                    help="x264 CRF / NVENC CQ, lower = better quality (default 21)")
    add_common(gp)
    gp.set_defaults(func=cmd_cut_gaps)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
