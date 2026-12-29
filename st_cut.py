#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cut long silent sections out of media files (re-encode video with NVENC/x264, audio with lame/aac)."""
from __future__ import annotations

import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

from st_core import (
    CUT_DONE_DIR,
    LOGS_DIR,
    OUTPUT_DIR,
    REPORTS_DIR,
    analyze_file,
    append_log,
    build_plan,
    cache_key,
    cache_path_for,
    cache_valid,
    ensure_dirs,
    file_lock,
    find_bin,
    fmt_hms,
    keep_segments,
    load_all_cache,
    load_cache_entry,
    natural_key,
    parse_clock,
    plan_workers,
    probe_media,
    save_cache_entry,
    write_text_atomic,
)

_LOG_LOCK = threading.Lock()
_ENCODER_LOCK = threading.Lock()
_NVENC_OK: bool | None = None
_FILTER_FILE_FLAGS: dict[str, str] = {}


def _filter_complex_file_flag(ffmpeg_bin: str) -> str:
    """Use FFmpeg 7+/9+ -/filter_complex when supported, else legacy -filter_complex_script."""
    cached = _FILTER_FILE_FLAGS.get(ffmpeg_bin)
    if cached:
        return cached
    flag = "-filter_complex_script"
    probe_path = None
    try:
        fd, probe_path = tempfile.mkstemp(prefix="ms_ffprobe_", suffix=".txt")
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write("[0:a:0]anull")
        r = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin",
             "-f", "lavfi", "-i", "anullsrc=d=0.02", "-/filter_complex", probe_path, "-f", "null", "-"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
        )
        if r.returncode == 0:
            flag = "-/filter_complex"
    except Exception:
        flag = "-filter_complex_script"
    finally:
        if probe_path:
            try:
                os.unlink(probe_path)
            except OSError:
                pass
    _FILTER_FILE_FLAGS[ffmpeg_bin] = flag
    return flag


def append_cut_log(record: dict) -> None:
    """Append one JSON object per line (safe across threads and processes)."""
    with _LOG_LOCK, file_lock("cut_log", timeout=15.0):
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOGS_DIR / "cut_log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def unique_old_path(src: str) -> Path:
    """Backup path for the untouched original: '<stem> - old.<ext>' (' - old2', ... if taken)."""
    p = Path(src)
    cand = p.parent / f"{p.stem} - old{p.suffix}"
    n = 2
    while cand.exists():
        cand = p.parent / f"{p.stem} - old{n}{p.suffix}"
        n += 1
    return cand


def parse_gap_indices(text: str, count: int) -> list[int]:
    """Parse a comma-separated list of 1-based gap numbers (duplicates ignored)."""
    out = []
    for part in str(text).replace(" ", "").split(","):
        if not part:
            continue
        try:
            n = int(part)
        except ValueError:
            raise ValueError(f"invalid gap number {part!r}; use numbers like 1,3")
        if n < 1 or n > count:
            raise ValueError(f"gap {n} is out of range 1..{count}")
        if n not in out:
            out.append(n)
    if not out:
        raise ValueError("no gaps selected")
    return sorted(out)


def parse_gap_ranges(text: str, count: int, duration: float) -> dict[int, tuple[float, float]]:
    """Parse manual gap overrides: 'INDEX=START-END,...' (1-based index; HH:MM:SS, MM:SS, or seconds)."""
    out: dict[int, tuple[float, float]] = {}
    for raw in str(text or "").split(","):
        item = raw.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(f"invalid range {item!r}; use INDEX=START-END (e.g. 1=01:50:00-02:09:00)")
        idx_s, span_s = item.split("=", 1)
        try:
            idx = int(idx_s.strip())
        except ValueError as exc:
            raise ValueError(f"invalid gap number {idx_s.strip()!r} in --ranges") from exc
        if idx < 1 or idx > count:
            raise ValueError(f"gap {idx} in --ranges is out of range 1..{count}")
        if "-" not in span_s:
            raise ValueError(f"invalid range {span_s.strip()!r} for gap {idx}; use START-END")
        s_txt, e_txt = span_s.split("-", 1)
        s = parse_clock(s_txt)
        e = parse_clock(e_txt)
        if s >= e:
            raise ValueError(f"gap {idx} range start must be before end ({s:.3f} >= {e:.3f})")
        if s > duration or e > duration + 0.05:
            raise ValueError(f"gap {idx} range exceeds file duration ({fmt_hms(duration)})")
        s = max(0.0, s)
        e = min(duration, e)
        if e - s < 0.2:
            raise ValueError(f"gap {idx} range is too short ({e - s:.2f}s; minimum 0.2s)")
        out[idx] = (round(s, 3), round(e, 3))
    return out


def _merge_cuts(cuts: list[list[float]]) -> list[list[float]]:
    """Sort and merge overlapping cut ranges so durations stay exact."""
    merged: list[list[float]] = []
    for c0, c1 in sorted(cuts):
        c0, c1 = float(c0), float(c1)
        if c1 <= c0:
            continue
        if merged and c0 <= merged[-1][1] + 1e-6:
            merged[-1][1] = max(merged[-1][1], c1)
        else:
            merged.append([round(c0, 3), round(c1, 3)])
    return merged


def _metadata_args(metadata: dict | None) -> list[str]:
    out: list[str] = []
    for key, val in (metadata or {}).items():
        if val is not None and str(val) != "":
            out += ["-metadata", f"{key}={val}"]
    return out


def _retire_cache(src: str) -> None:
    """Move the analysis cache of a replaced in-place source to cache/cut_done."""
    cpath = cache_path_for(src)
    if cpath.is_file():
        CUT_DONE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(cpath, CUT_DONE_DIR / cpath.name)
        except OSError:
            pass


def _install_output(tmp: Path, src: str, target: Path, in_place: bool,
                    replace_mode: str | None) -> tuple[Path | None, str]:
    """Move the verified temp output into place; returns (backup_path, error)."""
    if replace_mode == "backup_old":
        backup = unique_old_path(src)
        try:
            os.replace(src, backup)
        except OSError as exc:
            return None, f"could not rename the original to {backup.name}: {exc}"
        try:
            os.replace(tmp, target)
        except OSError as exc:
            try:
                os.replace(backup, src)
            except OSError:
                pass
            return None, f"could not move the new file into place: {exc}"
        return backup, ""
    try:
        os.replace(tmp, target)
    except OSError as exc:
        return None, f"could not move the new file into place: {exc}"
    if in_place and Path(src) != target:
        try:
            os.remove(src)
        except OSError:
            pass
    return None, ""


def nvenc_available() -> bool:
    try:
        r = subprocess.run(
            [find_bin("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
             "-f", "lavfi", "-i", "color=c=black:s=256x144:r=24",
             "-frames:v", "1", "-c:v", "h264_nvenc", "-preset", "p1", "-f", "null", "-"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
        )
        return r.returncode == 0
    except Exception:
        return False


def resolve_encoder(pref: str) -> str:
    global _NVENC_OK
    if pref == "x264":
        return "x264"
    with _ENCODER_LOCK:
        if _NVENC_OK is None:
            _NVENC_OK = nvenc_available()
        return "nvenc" if _NVENC_OK else "x264"


def _match_audio_bitrate_k(br: int) -> int:
    """Pick the nearest standard bitrate without inflating low-bitrate speech files."""
    if br <= 0:
        return 160
    kbps = br / 1000.0
    tiers = (32, 48, 64, 80, 96, 112, 128, 160, 192)
    return min(tiers, key=lambda t: abs(t - kbps))


def output_spec(entry: dict) -> dict:
    src_ext = os.path.splitext(entry["path"])[1].lower()
    if entry.get("has_video"):
        ext = ".mkv" if src_ext == ".mkv" else ".mp4"
        return {"ext": ext, "kind": "video"}
    br = int(entry.get("audio_bitrate") or 0)
    abr = _match_audio_bitrate_k(br)
    if src_ext == ".mp3":
        return {"ext": ".mp3", "kind": "mp3", "audio_bitrate_k": abr}
    if src_ext in (".aac", ".m4a", ".mp4", ".mov", ".webm", ".mkv"):
        return {"ext": ".m4a", "kind": "aac", "audio_bitrate_k": abr}
    if src_ext == ".wav":
        return {"ext": ".wav", "kind": "wav"}
    if src_ext == ".flac":
        return {"ext": ".flac", "kind": "flac"}
    if src_ext in (".ogg", ".opus"):
        return {"ext": ".opus" if src_ext == ".opus" else ".ogg", "kind": "opus"}
    return {"ext": ".m4a", "kind": "aac", "audio_bitrate_k": abr}


def mirrored_target(src: str, out_dir: str, new_ext: str) -> Path:
    drive, rest = os.path.splitdrive(os.path.abspath(src))
    rest = rest.lstrip("\\/")
    parts = []
    if drive:
        parts.append(drive.rstrip(":"))
    parts.extend([p for p in rest.replace("/", "\\").split("\\") if p])
    rel = Path(*parts) if parts else Path(os.path.basename(src))
    target = Path(out_dir) / rel
    if new_ext:
        target = target.with_suffix(new_ext)
    return target


def build_filter(segs, has_video: bool) -> str:
    lines = []
    v_labels = []
    a_labels = []
    for i, (s, e) in enumerate(segs):
        if has_video:
            lines.append(f"[0:v:0]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{i}]")
            v_labels.append(f"[v{i}]")
        lines.append(f"[0:a:0]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{i}]")
        a_labels.append(f"[a{i}]")
    n = len(segs)
    if has_video:
        pairs = "".join(v + a for v, a in zip(v_labels, a_labels))
        lines.append(f"{pairs}concat=n={n}:v=1:a=1[vout][aout]")
    else:
        lines.append(f"{''.join(a_labels)}concat=n={n}:v=0:a=1[aout]")
    return ";\n".join(lines) + "\n"


def _should_seek_inputs(duration: float, segs: list[tuple[float, float]]) -> bool:
    """Use per-segment -ss/-t inputs when skipping enough silence to beat full decode."""
    kept = sum(e - s for s, e in segs)
    skipped = duration - kept
    return len(segs) <= 24 and skipped >= max(5.0, len(segs) * 4.0)


def _build_seek_concat_filter(n: int, has_video: bool) -> str:
    lines = []
    v_labels = []
    a_labels = []
    for i in range(n):
        if has_video:
            lines.append(f"[{i}:v:0]setpts=PTS-STARTPTS[v{i}]")
            v_labels.append(f"[v{i}]")
        lines.append(f"[{i}:a:0]asetpts=PTS-STARTPTS[a{i}]")
        a_labels.append(f"[a{i}]")
    if has_video:
        pairs = "".join(v + a for v, a in zip(v_labels, a_labels))
        lines.append(f"{pairs}concat=n={n}:v=1:a=1[vout][aout]")
    else:
        lines.append(f"{''.join(a_labels)}concat=n={n}:v=0:a=1[aout]")
    return ";\n".join(lines) + "\n"


def encode_args(spec: dict, encoder: str, quality: int) -> list[str]:
    kind = spec["kind"]
    if kind == "video":
        if encoder == "nvenc":
            v = ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr",
                 "-cq", str(int(quality)), "-b:v", "0", "-maxrate", "6M", "-bufsize", "12M",
                 "-pix_fmt", "yuv420p"]
        else:
            v = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(int(quality)),
                 "-pix_fmt", "yuv420p"]
        return v + ["-c:a", "aac", "-b:a", "160k"]
    if kind == "mp3":
        return ["-c:a", "libmp3lame", "-b:a", f"{spec['audio_bitrate_k']}k", "-id3v2_version", "3"]
    if kind == "aac":
        return ["-c:a", "aac", "-b:a", f"{spec['audio_bitrate_k']}k"]
    if kind == "wav":
        return ["-c:a", "pcm_s16le"]
    if kind == "flac":
        return ["-c:a", "flac", "-compression_level", "5"]
    if kind == "opus":
        return ["-c:a", "libopus", "-b:a", "96k"]
    return ["-c:a", "aac", "-b:a", "160k"]


def run_ffmpeg(cmd: list[str], total_s: float, label: str = "", show_progress: bool = True) -> tuple[int, str]:
    err_file = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=err_file,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    tty = show_progress and sys.stdout.isatty()
    last_print = 0.0
    speed = ""
    cur_us = 0
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not show_progress:
                continue
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    cur_us = int(line.split("=", 1)[1])
                except ValueError:
                    pass
            elif line.startswith("speed="):
                speed = line.split("=", 1)[1].strip()
            elif line in ("progress=continue", "progress=end"):
                now = time.time()
                if tty or now - last_print >= 60 or line == "progress=end":
                    pct = min(100.0, 100.0 * (cur_us / 1e6) / total_s) if total_s > 0 else 0.0
                    msg = f"    {label} {pct:5.1f}% | speed {speed or '?'}"
                    if tty:
                        sys.stdout.write("\r" + msg + "   ")
                        sys.stdout.flush()
                    else:
                        print(msg, flush=True)
                    last_print = now
    finally:
        rc = proc.wait()
        if tty:
            sys.stdout.write("\n")
            sys.stdout.flush()
        try:
            proc.stdout.close()
        except Exception:
            pass
    err_file.seek(0)
    err_text = err_file.read().decode("utf-8", "replace").strip()
    err_file.close()
    return rc, err_text


def verify_output(path: Path, expected_s: float, expect_video: bool) -> tuple[bool, str, float]:
    try:
        info = probe_media(str(path))
    except Exception as exc:  # noqa: BLE001
        return False, f"probe failed: {exc}", 0.0
    if info["size"] <= 10_000:
        return False, "output file is too small", info["duration"]
    if expect_video and not info["has_video"]:
        return False, "video stream missing from output", info["duration"]
    if not info["has_audio"]:
        return False, "audio stream missing from output", info["duration"]
    tol = max(1.5, min(8.0, expected_s * 0.002 + 1.0))
    if abs(info["duration"] - expected_s) > tol:
        return False, f"duration mismatch: got {info['duration']:.2f}s, expected {expected_s:.2f}s", info["duration"]
    return True, "", info["duration"]


def _free_bytes(near: Path) -> int:
    p = near if near.exists() else near.parent
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except Exception:
        return 0


def _drive_of(path) -> str:
    return os.path.splitdrive(os.path.abspath(str(path)))[0].upper()


def _finalize_cut_log(
    *, src: str, target: Path, args, replace_mode: str | None, backup: Path | None,
    metadata: dict | None, duration: float, expected_keep: float, cut_seconds: float,
    src_size: int, out_size: int, gaps_cut: int, segments_kept: int,
    encoder_label: str, quality: int | None, elapsed: float, out_dur: float,
    smart: bool = False, planned_cut_seconds: float | None = None,
) -> dict:
    """Append a cut_log.jsonl record and return the standardized result dict."""
    mode = "in_place" if args.in_place else "out_dir"
    if smart:
        mode += "+smart_copy"
    if replace_mode == "backup_old":
        mode += "+backup_old"
    record = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "source": src,
        "target": str(target),
        "duration_before": duration,
        "duration_after": round(expected_keep, 3),
        "cut_seconds": round(cut_seconds, 3),
        "size_before": src_size,
        "size_after": out_size,
        "gaps_cut": gaps_cut,
        "segments_kept": segments_kept,
        "encoder": encoder_label,
        "quality": quality,
        "min_silence": args.min_silence,
        "pad": args.pad,
        "elapsed_sec": round(elapsed, 1),
        "out_duration_probe": round(out_dur, 3),
    }
    if smart:
        record["planned_cut_seconds"] = planned_cut_seconds
        record["segments_temp"] = "none"
    if backup is not None:
        record["backup"] = str(backup)
    if metadata:
        record["metadata"] = dict(metadata)
    append_cut_log(record)
    result = {
        "status": "ok", "target": str(target), "out_dur": out_dur, "out_size": out_size,
        "elapsed": elapsed, "expected_keep": expected_keep,
    }
    if smart:
        result["smart"] = True
    if backup is not None:
        result["backup"] = str(backup)
    return result


def cut_one_exact(entry: dict, plan: dict, args, encoder: str, *,
                  target: Path | None = None, replace_mode: str | None = None,
                  metadata: dict | None = None, show_progress: bool = True) -> dict:
    src = entry["path"]
    duration = float(entry["duration"])
    segs = keep_segments(duration, plan["cuts"])
    if len(segs) == 0:
        return {"status": "skip", "error": "nothing left after cutting"}
    spec = output_spec(entry)
    expected_keep = sum(e - s for s, e in segs)
    src_size = os.path.getsize(src)
    factor = 1.25 if spec["kind"] == "video" else 1.08
    est_out = max(512 * 1024, int(src_size * (expected_keep / max(duration, 1.0)) * factor))

    if target is None:
        if args.in_place:
            src_ext = os.path.splitext(src)[1].lower()
            target = Path(src).with_suffix(spec["ext"]) if spec["ext"] != src_ext else Path(src)
        else:
            target = mirrored_target(src, str(args.out_dir), spec["ext"])
    if args.in_place:
        if replace_mode is None and target != Path(src) and target.exists():
            return {"status": "fail", "error": f"target already exists: {target}"}
    elif target.exists() and not args.overwrite:
        return {"status": "skip_existing", "target": str(target)}

    free = _free_bytes(target.parent)
    if free < est_out * 1.15 + 200 * 1024 * 1024:
        return {"status": "fail", "error": (
            f"not enough free space near target: need about {est_out / 1e6:.0f} MB (+ margin), "
            f"free {free / 1e6:.0f} MB"
        )}

    target.parent.mkdir(parents=True, exist_ok=True)
    tag = cache_key(src)[:8]
    tmp = target.parent / f".{target.stem}.{tag}.cutting{spec['ext']}"
    filter_tmp = target.parent / f".{target.stem}.{tag}.filter.txt"
    started = time.time()
    use_seek = _should_seek_inputs(duration, segs)
    try:
        ffmpeg_bin = find_bin("ffmpeg")
        cmd = [
            ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostats", "-nostdin", "-y",
            "-progress", "pipe:1",
        ]
        if use_seek:
            # Seek straight to each kept segment so long silent gaps are never decoded.
            for s, e in segs:
                cmd += ["-ss", f"{s:.3f}", "-t", f"{max(0.01, e - s):.3f}", "-i", src]
            filter_tmp.write_text(_build_seek_concat_filter(len(segs), spec["kind"] == "video"), encoding="ascii")
        else:
            cmd += ["-i", src]
            filter_tmp.write_text(build_filter(segs, spec["kind"] == "video"), encoding="ascii")
        cmd += [_filter_complex_file_flag(ffmpeg_bin), str(filter_tmp)]
        if spec["kind"] == "video":
            cmd += ["-map", "[vout]", "-map", "[aout]"]
        else:
            cmd += ["-map", "[aout]"]
        cmd += ["-map_metadata", "0", "-map_chapters", "-1"]
        cmd += _metadata_args(metadata)
        cmd += encode_args(spec, encoder, args.quality)
        if spec["ext"] in (".mp4", ".m4a", ".mov"):
            cmd += ["-movflags", "+faststart"]
        elif spec["ext"] == ".mkv":
            cmd += ["-f", "matroska"]
        cmd += [str(tmp)]

        rc, err_text = run_ffmpeg(cmd, expected_keep, label=target.name[:40], show_progress=show_progress)
        if rc != 0:
            tail = "\n".join(err_text.splitlines()[-4:])
            return {"status": "fail", "error": f"ffmpeg failed (rc={rc}): {tail}"}
        if not tmp.is_file():
            return {"status": "fail", "error": "ffmpeg reported success but output file is missing"}
        ok, msg, out_dur = verify_output(tmp, expected_keep, spec["kind"] == "video")
        if not ok:
            return {"status": "fail", "error": f"verification failed: {msg}"}

        out_size = tmp.stat().st_size
        backup, install_err = _install_output(tmp, src, target, bool(args.in_place), replace_mode)
        if install_err:
            return {"status": "fail", "error": install_err}
        if args.in_place:
            _retire_cache(src)
        return _finalize_cut_log(
            src=src, target=target, args=args, replace_mode=replace_mode, backup=backup,
            metadata=metadata, duration=duration, expected_keep=expected_keep,
            cut_seconds=plan["cut_seconds"], src_size=src_size, out_size=out_size,
            gaps_cut=len(plan["cuts"]), segments_kept=len(segs),
            encoder_label=encoder if spec["kind"] == "video" else "audio",
            quality=args.quality, elapsed=time.time() - started, out_dur=out_dur,
        )
    except Exception as exc:  # noqa: BLE001
        return {"status": "fail", "error": f"{type(exc).__name__}: {exc}"}
    finally:
        for f in (filter_tmp, tmp):
            try:
                if f.exists():
                    f.unlink()
            except OSError:
                pass


def _task_target(entry: dict, args) -> tuple[dict, Path]:
    spec = output_spec(entry)
    if args.in_place:
        src = entry["path"]
        src_ext = os.path.splitext(src)[1].lower()
        target = Path(src).with_suffix(spec["ext"]) if spec["ext"] != src_ext else Path(src)
    else:
        target = mirrored_target(entry["path"], str(args.out_dir), spec["ext"])
    return spec, target


def get_keyframe_times(path: str) -> list[float]:
    """Return sorted zero-based video keyframe timestamps (seconds) via ffprobe packet flags."""
    ffprobe = find_bin("ffprobe")
    start_time = 0.0
    sr = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=start_time",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        capture_output=True, timeout=60,
    )
    try:
        val = sr.stdout.decode("utf-8", "replace").strip()
        if val and val != "N/A":
            start_time = max(0.0, float(val))
    except ValueError:
        start_time = 0.0

    r = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", path],
        capture_output=True, timeout=600,
    )
    times = []
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        parts = line.strip().split(",")
        if len(parts) < 2:
            continue
        t, flags = parts[0].strip(), parts[1].strip()
        if "K" not in flags:
            continue
        try:
            times.append(max(0.0, float(t) - start_time))
        except ValueError:
            continue
    times.sort()
    out = []
    for t in times:
        if not out or t - out[-1] > 1e-3:
            out.append(t)
    return out


def plan_smart_segments(segs, keyframes, duration):
    """Widen keep segments to keyframe boundaries (floor at start, ceil at end) so stream copy is safe.

    Start is moved back to the previous keyframe and end is moved forward to the next keyframe,
    therefore no speech is ever lost; at most a few extra seconds of silence are kept near cuts.
    Returns None when the keyframes are too sparse to cut meaningfully.
    """
    import bisect
    if not keyframes:
        return None
    out = []
    for s, e in segs:
        if s <= 0.001:
            ks = 0.0
        else:
            i = bisect.bisect_right(keyframes, s + 1e-3) - 1
            ks = keyframes[i] if i >= 0 else 0.0
        is_last = e >= duration - 0.05
        if is_last:
            end = duration
        else:
            j = bisect.bisect_left(keyframes, e - 1e-3)
            if j >= len(keyframes):
                return None
            end = keyframes[j]
            if end <= ks + 0.05:
                return None
        if end - ks < 0.25:
            return None
        if out and ks <= out[-1][1] + 0.05:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([ks, end])
    if not out:
        return None
    return [(round(a, 6), round(b, 6)) for a, b in out]


def _concat_inpoint_text(src: str, smart: list[tuple[float, float]], duration: float,
                         *, video_offsets: bool = True) -> str:
    """Build a concat-demuxer list reading kept ranges directly from `src` (no temp segment files)."""
    pp = str(src).replace("\\", "/").replace("'", "'\\''")
    lines = []
    for idx, (ks, ke) in enumerate(smart):
        lines.append(f"file '{pp}'")
        # Keep the tested +1ms / -20ms offsets for video so ffmpeg never lands on the previous keyframe.
        if ks > 0.001:
            lines.append(f"inpoint {ks + (0.001 if video_offsets else 0.0):.6f}")
        if not (idx == len(smart) - 1 and ke >= duration - 0.05):
            lines.append(f"outpoint {max(0.02, ke - (0.020 if video_offsets else 0.0)):.6f}")
    return "\n".join(lines) + "\n"


def cut_one_smart(entry: dict, plan: dict, args, spec: dict, target: Path, *,
                  replace_mode: str | None = None, metadata: dict | None = None) -> dict:
    """Lossless stream-copy cut via direct concat inpoint/outpoint (keyframes for video, frames for MP3)."""
    if not args.in_place and target.exists() and not args.overwrite:
        return {"status": "skip_existing", "target": str(target)}
    src = entry["path"]
    if args.in_place and target != Path(src) and target.exists():
        return {"status": "fail", "error": f"target already exists: {target}"}
    is_video = spec["kind"] == "video"
    duration = float(entry["duration"])
    segs = keep_segments(duration, plan["cuts"])
    if is_video:
        try:
            keyframes = get_keyframe_times(src)
        except Exception as exc:  # noqa: BLE001
            return {"status": "fallback", "error": f"keyframe probe failed: {exc}"}
        smart = plan_smart_segments(segs, keyframes, duration)
        if smart is None:
            return {"status": "fallback", "error": "keyframes too sparse for a smart cut"}
        smart_total = sum(b - a for a, b in smart)
        if smart_total >= duration - 0.5 * plan["cut_seconds"]:
            return {"status": "fallback", "error": "smart cut would keep too much of the silence"}
    else:
        smart = segs
        if not smart:
            return {"status": "fallback", "error": "no segments left for smart copy"}
        smart_total = sum(b - a for a, b in smart)
    src_size = os.path.getsize(src)
    # Direct concat demuxer avoids intermediate segment files, so only ~1x source
    # is needed on the target drive for the output copy.
    target_free = _free_bytes(target.parent)
    tmp_need = int(src_size * 1.03) + 250 * 1024 * 1024
    if target_free < tmp_need:
        return {"status": "fallback", "error": (
            f"not enough free space for the lossless output copy (need about {tmp_need / 1e6:.0f} MB, "
            f"free {target_free / 1e6:.0f} MB); using re-encode instead"
        )}
    target.parent.mkdir(parents=True, exist_ok=True)
    tag = cache_key(src)[:8]
    list_path = target.parent / f".{target.stem}.{tag}.concat.txt"
    tmp_out = target.parent / f".{target.stem}.{tag}.cutting{spec['ext']}"
    print(f"  smart copy: {len(smart)} segment(s), direct concat (no temp segments)")
    started = time.time()
    try:
        list_path.write_text(_concat_inpoint_text(src, smart, duration, video_offsets=is_video), encoding="utf-8")
        # Add `src` as input 1 only to copy container metadata (concat list input 0 has none).
        maps = ["-map", "0:v:0?", "-map", "0:a:0?"] if is_video else ["-map", "0:a:0"]
        cmd = [
            find_bin("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostats", "-nostdin", "-y",
            "-f", "concat", "-safe", "0", "-i", str(list_path), "-i", src,
            *maps,
            "-c", "copy", "-map_metadata", "1", "-map_chapters", "-1",
        ]
        cmd += _metadata_args(metadata)
        if spec["ext"] in (".mp4", ".m4a", ".mov"):
            cmd += ["-movflags", "+faststart"]
        elif spec["ext"] == ".mkv":
            cmd += ["-f", "matroska"]
        elif spec["ext"] == ".mp3":
            cmd += ["-id3v2_version", "3"]
        cmd += [str(tmp_out)]
        r = subprocess.run(cmd, capture_output=True, timeout=3600)
        if r.returncode != 0 or not tmp_out.is_file():
            err = r.stderr.decode("utf-8", "replace").strip().splitlines()
            return {"status": "fallback", "error": f"concat failed: {err[-1] if err else 'rc=' + str(r.returncode)}"}
        ok, msg, out_dur = verify_output(tmp_out, smart_total, is_video)
        if not ok:
            return {"status": "fallback", "error": f"verification failed: {msg}"}
        out_size = tmp_out.stat().st_size
        backup, install_err = _install_output(tmp_out, src, target, bool(args.in_place), replace_mode)
        if install_err:
            return {"status": "fail", "error": install_err}
        if args.in_place:
            _retire_cache(src)
        result = _finalize_cut_log(
            src=src, target=target, args=args, replace_mode=replace_mode, backup=backup,
            metadata=metadata, duration=duration, expected_keep=smart_total,
            cut_seconds=duration - smart_total, src_size=src_size, out_size=out_size,
            gaps_cut=len(plan["cuts"]), segments_kept=len(smart),
            encoder_label="copy", quality=None, elapsed=time.time() - started,
            out_dur=out_dur, smart=True, planned_cut_seconds=plan["cut_seconds"],
        )
        result["extra_kept"] = round(smart_total - plan["keep_seconds"], 2)
        return result
    finally:
        for f in (list_path, tmp_out):
            try:
                if f.exists():
                    f.unlink()
            except OSError:
                pass


def cut_one(entry: dict, plan: dict, args, encoder: str | None = None, *,
            target: Path | None = None, replace_mode: str | None = None,
            metadata: dict | None = None, show_progress: bool = True) -> dict:
    spec = output_spec(entry)
    if target is None:
        spec, target = _task_target(entry, args)
    # Lock source and target in sorted key order so concurrent GUI/CLI/MCP calls cannot collide.
    lock_keys = sorted({cache_key(entry["path"]), cache_key(str(target))})
    with ExitStack() as stack:
        try:
            for lk in lock_keys:
                stack.enter_context(file_lock(f"media_{lk}", timeout=0.0))
        except TimeoutError:
            return {
                "status": "fail",
                "error": "file is currently being processed by another instance (GUI, CLI, or MCP)",
            }
        if getattr(args, "mode", "smart") == "smart" and spec["kind"] in ("video", "mp3"):
            res = cut_one_smart(entry, plan, args, spec, target,
                                replace_mode=replace_mode, metadata=metadata)
            if res.get("status") != "fallback":
                return res
            print(f"  [smart copy unavailable -> exact re-encode] {res.get('error')}")
        enc = encoder if encoder is not None else (
            resolve_encoder(getattr(args, "encoder", "auto")) if spec["kind"] == "video" else "x264"
        )
        return cut_one_exact(entry, plan, args, enc, target=target,
                             replace_mode=replace_mode, metadata=metadata,
                             show_progress=show_progress)


def _disk_cap(plans: list[dict], max_w: int) -> int:
    """Cap concurrent workers so simultaneous temp outputs fit comfortably on each target drive."""
    if max_w <= 1:
        return 1
    per_drive_max: dict[str, int] = {}
    for p in plans:
        d = _drive_of(p["target"])
        need = int(p["est_out"] * 1.15) + 200 * 1024 * 1024
        if need > per_drive_max.get(d, 0):
            per_drive_max[d] = need
    cap = max_w
    for d, need in per_drive_max.items():
        free = _free_bytes(Path(d + "\\"))
        usable = max(0, free - 350 * 1024 * 1024)
        cap = min(cap, max(1, usable // max(1, need)))
    return max(1, cap)


def _plan_cut_group_workers(plans: list[dict], is_video: bool, mode: str,
                            encoder: str | None, requested: int) -> int:
    """Pick concurrent ffmpeg count for a batch based on measured speed and safety."""
    n = len(plans)
    if n <= 1:
        return n
    if requested and int(requested) > 0:
        return max(1, min(int(requested), n))
    if not is_video:
        # Single-threaded audio encoders (libmp3lame/aac) scale well up to physical cores.
        base = plan_workers(n)["workers"]
    elif mode == "exact" and encoder == "nvenc":
        # Two concurrent NVENC pipelines hide decode/mux gaps without thrashing one chip.
        base = min(2, plan_workers(n)["workers"])
    else:
        # smart copy is I/O-bound on a single NVMe; libx264 already multithreads across cores.
        return 1
    return _disk_cap(plans, base)


def run_cut_command(args) -> int:
    ensure_dirs()
    if args.in_place and args.out:
        print("Use either --in-place or --out DIR, not both.")
        return 2
    args.out_dir = None if args.in_place else Path(args.out or OUTPUT_DIR).resolve()

    entries = load_all_cache()
    total_cached = len(entries)
    if args.only:
        entries = [e for e in entries if any(s.lower() in e["path"].lower() for s in args.only)]
    missing_entries = [e for e in entries if not os.path.isfile(str(e.get("path", "")))]
    if missing_entries:
        entries = [e for e in entries if os.path.isfile(str(e.get("path", "")))]
        print(f"[warn] skipping {len(missing_entries)} missing cached file(s); run 'report --prune-missing' to retire them.")
    entries.sort(key=lambda e: natural_key(e["path"]))

    statuses = Counter()
    all_plans = []
    mode_pref = getattr(args, "mode", "smart")
    for e in entries:
        plan = build_plan(e, args.min_silence, args.pad, args.max_gap_peak_db)
        statuses[plan["status"]] += 1
        if plan["status"] != "ok":
            continue
        spec, target = _task_target(e, args)
        segs = keep_segments(float(e["duration"]), plan["cuts"])
        if not segs:
            continue
        expected_keep = sum(b - a for a, b in segs)
        src_size = e["size"]
        # Smart copy keeps a subset of original packets; static silence is cheap so output ~ source.
        if spec["kind"] == "video" and mode_pref == "smart":
            est_out = int(src_size * 1.01)
            est_kind = "copy<=src"
        elif spec["kind"] == "mp3" and mode_pref == "smart":
            est_out = int(src_size * (expected_keep / max(float(e["duration"]), 1.0)) * 1.02)
            est_kind = "copy"
        else:
            factor = 1.25 if spec["kind"] == "video" else 1.08
            est_out = int(src_size * (expected_keep / max(float(e["duration"]), 1.0)) * factor)
            est_kind = "reencode"
        all_plans.append({
            "entry": e, "plan": plan, "spec": spec, "target": target,
            "segs": segs, "expected_keep": expected_keep, "est_out": est_out,
            "est_kind": est_kind, "src_size": src_size,
        })

    if args.limit and args.limit > 0:
        all_plans = all_plans[: args.limit]

    if not entries:
        if total_cached and args.only:
            print(f"No cached files match --only {' / '.join(args.only)!r} ({total_cached} cached files).")
        else:
            print("No cached scan results. Run 'scan' first.")
        return 1

    print(f"Cached files: {len(entries)} | with long silence: {statuses.get('ok', 0)} | "
          f"no long silence: {statuses.get('no_silence', 0)} | no speech: {statuses.get('no_speech', 0)}")
    if not all_plans:
        print("Nothing to cut.")
        return 0

    total_before = sum(float(p["entry"]["duration"]) for p in all_plans)
    total_after = sum(p["expected_keep"] for p in all_plans)
    total_cut = total_before - total_after
    est_total = sum(p["est_out"] for p in all_plans)
    src_total = sum(p["src_size"] for p in all_plans)
    mode_text = "IN-PLACE (replace originals)" if args.in_place else f"to folder: {args.out_dir}"
    print(f"Files to cut: {len(all_plans)} | mode: {mode_text}")
    print(f"Duration: {fmt_hms(total_before)} -> {fmt_hms(total_after)}  (removed {fmt_hms(total_cut)}, "
          f"{100.0 * total_cut / max(total_before, 1e-9):.1f}%)")
    print(f"Size: source {src_total / 1e9:.2f} GB | estimated output {est_total / 1e9:.2f} GB"
          + ("  (lossless copy: output can be nearly as large as the source)" if mode_pref == "smart" and any(p["est_kind"] == "copy<=src" for p in all_plans) else ""))
    MB = 1024 * 1024
    if args.out_dir is not None:
        free = _free_bytes(args.out_dir)
        smart_ps = [p for p in all_plans if p["est_kind"] == "copy<=src"]
        other_ps = [p for p in all_plans if p["est_kind"] != "copy<=src"]
        max_smart = max([p["est_out"] for p in smart_ps] + [0])
        max_other = max([p["est_out"] for p in other_ps] + [0])
        temp_need = max(1.05 * max_smart, 1.2 * max_other) + 350 * MB
        need_total = est_total + temp_need
        warn = free < need_total
        print(f"Free space at output: {free / 1e9:.1f} GB | estimated outputs {est_total / 1e9:.2f} GB + temp ~{temp_need / 1e9:.2f} GB"
              f" = peak ~{need_total / 1e9:.2f} GB" + ("  [WARNING: might not be enough; files that do not fit fall back to re-encode or fail]" if warn else ""))
    else:
        drives = sorted({os.path.splitdrive(p["entry"]["path"])[0] for p in all_plans})
        for d in drives:
            ps = [p for p in all_plans if os.path.splitdrive(p["entry"]["path"])[0] == d]
            smart_ps = [p for p in ps if p["est_kind"] == "copy<=src"]
            other_ps = [p for p in ps if p["est_kind"] != "copy<=src"]
            max_smart = max([p["est_out"] for p in smart_ps] + [0])
            max_other = max([p["est_out"] for p in other_ps] + [0])
            temp_need = max(1.05 * max_smart, 1.2 * max_other) + 350 * MB
            free = _free_bytes(Path(d + chr(92)))
            warn = free < temp_need
            msg = f"Free space on {d}\\: {free / 1e9:.1f} GB | max single-file temp on this drive ~{temp_need / 1e9:.2f} GB"
            print(msg + ("  [WARNING: some files may fall back to re-encode or fail]" if warn else ""))

    # write cut plan csv atomically
    plan_csv = REPORTS_DIR / "cut_plan.csv"
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["n", "path", "duration_s", "keep_s", "cut_s", "cut_hms", "cut_pct", "gaps_cut",
                "target", "mode", "est_out_mb", "source_mb", "status_note"])
    for i, p in enumerate(all_plans, 1):
        e, plan = p["entry"], p["plan"]
        note = ""
        if p["target"].exists() and not args.in_place and not args.overwrite:
            note = "output already exists (will skip)"
        w.writerow([
            i, e["path"], f"{float(e['duration']):.2f}", f"{p['expected_keep']:.2f}",
            f"{plan['cut_seconds']:.2f}", fmt_hms(plan["cut_seconds"]), f"{plan['cut_pct']:.2f}",
            len(plan["cuts"]), str(p["target"]), "in_place" if args.in_place else "out_dir",
            round(p["est_out"] / 1e6, 1), round(p["src_size"] / 1e6, 1), note,
        ])
    write_text_atomic(plan_csv, buf.getvalue(), encoding="utf-8-sig")
    show = all_plans[:40]
    for i, p in enumerate(show, 1):
        e, plan = p["entry"], p["plan"]
        print(f"  [{i}] {os.path.basename(e['path'])} | {fmt_hms(e['duration'])} -> {fmt_hms(p['expected_keep'])} "
              f"| cut {fmt_hms(plan['cut_seconds'])} in {len(plan['cuts'])} gap(s) | {plan['cut_pct']:.1f}%")
    if len(all_plans) > len(show):
        print(f"  ... and {len(all_plans) - len(show)} more (full list: {plan_csv})")
    print(f"Plan saved: {plan_csv}")

    if args.dry_run:
        print("Dry run only: nothing was modified.")
        return 0

    # Guard against two distinct sources mapping to the same target (e.g. .aac and .m4a).
    seen_targets: dict[str, str] = {}
    unique_plans: list[dict] = []
    pre_failures: list[tuple[str, str]] = []
    for p in all_plans:
        tk = os.path.normcase(os.path.abspath(str(p["target"])))
        if tk in seen_targets:
            msg = f"target path collides with {seen_targets[tk]}: {p['target']}"
            pre_failures.append((p["entry"]["path"], msg))
            print(f"  FAILED {p['entry']['path']}: {msg}", flush=True)
            append_log("cut_run.log", f"FAIL {p['entry']['path']}: {msg}")
        else:
            seen_targets[tk] = p["entry"]["path"]
            unique_plans.append(p)

    video_plans = [p for p in unique_plans if p["spec"]["kind"] == "video"]
    audio_plans = [p for p in unique_plans if p["spec"]["kind"] != "video"]
    has_video = bool(video_plans)
    mode = getattr(args, "mode", "smart")
    req_workers = int(getattr(args, "workers", 0) or 0)
    # Resolve NVENC lazily in smart mode so we skip the startup probe when copy succeeds.
    encoder = resolve_encoder(args.encoder) if (has_video and mode == "exact") else None
    if has_video:
        if mode == "smart":
            print("Video mode: smart lossless stream copy (direct concat, cuts aligned to keyframes; "
                  "fallback encoder resolved only if needed)")
        else:
            print(f"Video mode: exact re-encode | encoder {'h264_nvenc (GPU)' if encoder == 'nvenc' else 'libx264 (CPU)'} "
                  f"| quality {args.quality}")

    ok_count = 0
    skip_existing = 0
    failures = list(pre_failures)
    done_idx = len(pre_failures)
    total_n = len(all_plans)
    t_all = time.time()

    def _report_result(p: dict, res: dict) -> None:
        nonlocal ok_count, skip_existing, done_idx
        done_idx += 1
        e = p["entry"]
        st = res.get("status")
        if st == "ok":
            ok_count += 1
            suffix = ""
            if res.get("smart") and res.get("extra_kept"):
                suffix = f", +{res['extra_kept']:.1f}s keyframe margin kept"
            print(f"  [{done_idx}/{total_n}] OK in {res['elapsed']:.1f}s -> {res['target']} "
                  f"({res['out_size'] / 1e6:.1f} MB, {fmt_hms(res['out_dur'])}{suffix})", flush=True)
            append_log("cut_run.log", f"OK {e['path']} -> {res['target']} ({res['elapsed']:.1f}s)")
        elif st == "skip_existing":
            skip_existing += 1
            print(f"  [{done_idx}/{total_n}] skipped (output exists): {res.get('target')}", flush=True)
        else:
            failures.append((e["path"], res.get("error", "unknown error")))
            print(f"  [{done_idx}/{total_n}] FAILED {e['path']}: {res.get('error')}", flush=True)
            append_log("cut_run.log", f"FAIL {e['path']}: {res.get('error')}")

    def _run_group(group: list[dict], is_video: bool, label: str) -> None:
        if not group:
            return
        w = _plan_cut_group_workers(group, is_video, mode, encoder, req_workers)
        if w <= 1:
            for p in group:
                e, plan = p["entry"], p["plan"]
                meta = {"title": Path(e["path"]).stem} if getattr(args, "set_title", False) else None
                print(f"[{done_idx + 1}/{total_n}] {e['path']}", flush=True)
                try:
                    res = cut_one(e, plan, args, encoder, metadata=meta)
                except Exception as exc:  # noqa: BLE001
                    res = {"status": "fail", "error": f"{type(exc).__name__}: {exc}"}
                _report_result(p, res)
            return
        import concurrent.futures as cf
        w_mode = "manual" if req_workers > 0 else "auto"
        print(f"Running {len(group)} {label} job(s) with {w} parallel worker(s) ({w_mode}).", flush=True)
        def _job(p: dict) -> dict:
            meta = {"title": Path(p["entry"]["path"]).stem} if getattr(args, "set_title", False) else None
            try:
                return cut_one(p["entry"], p["plan"], args, encoder, metadata=meta, show_progress=False)
            except Exception as exc:  # noqa: BLE001
                return {"status": "fail", "error": f"{type(exc).__name__}: {exc}"}
        with cf.ThreadPoolExecutor(max_workers=w) as ex:
            futs = {ex.submit(_job, p): p for p in group}
            for fut in cf.as_completed(futs):
                _report_result(futs[fut], fut.result())

    _run_group(audio_plans, is_video=False, label="audio")
    _run_group(video_plans, is_video=True, label="video")

    print(f"\nDone in {fmt_hms(time.time() - t_all)}: {ok_count} cut, {skip_existing} skipped, {len(failures)} failed.")
    if failures:
        print("Failures:")
        for path_, err_ in failures:
            print(f"  - {path_}: {err_}")
    if args.in_place and ok_count > 0:
        # rebuild report so it reflects the files that are still un-cut
        try:
            from st_report import generate_report
            first = all_plans[0]["entry"]
            thr = float((first.get("params") or {}).get("threshold", 0.5))
            stats = generate_report(args.min_silence, args.pad, args.max_gap_peak_db,
                                    vad_threshold=thr, lang=getattr(args, "lang", "en"))
            print(f"Report rebuilt: {stats['total_files']} files remain in report.")
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] could not rebuild report: {exc}")
    return 1 if failures else 0


def run_cut_gaps_command(args) -> int:
    """Remove chosen gaps from one scanned file.

    The untouched original is renamed to <stem> - old.<ext> ( - old2, ... if taken), the
    new file keeps the original name with title metadata set to the file
    stem (original artist/contributors and other tags are preserved), and the new file is re-analyzed so reports show its remaining gaps.
    """
    ensure_dirs()
    src = os.path.abspath(args.path)
    if not os.path.isfile(src):
        print(f"ERROR: file not found: {src}")
        return 2
    entry = load_cache_entry(src)
    if not isinstance(entry, dict) or not entry.get("ok"):
        print("ERROR: no scan result for this file. Run 'scan' first.")
        return 2
    thr = float((entry.get("params") or {}).get("threshold", 0.5))
    if not cache_valid(entry, src, os.stat(src), thr):
        print("ERROR: the scan result for this file is outdated (file changed). Run 'scan' again first.")
        return 2
    plan = build_plan(entry, args.min_silence, args.pad, args.max_gap_peak_db)
    notes = plan["notes"]
    if not notes:
        print(f"ERROR: this file has no silence gap of {fmt_hms(args.min_silence)} or more "
              "with the current settings.")
        return 2
    try:
        picks = parse_gap_indices(args.gaps, len(notes))
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    duration = float(entry["duration"])
    overrides: dict[int, tuple[float, float]] = {}
    ranges_arg = getattr(args, "ranges", None)
    if ranges_arg:
        try:
            overrides = parse_gap_ranges(ranges_arg, len(notes), duration)
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 2
        extra = sorted(i for i in overrides if i not in picks)
        if extra:
            print("ERROR: --ranges includes unselected gap(s): " + ", ".join(str(i) for i in extra))
            return 2
    picked = [notes[i - 1] for i in picks]
    blocked = [i for i, n in zip(picks, picked) if not n.get("cut") and i not in overrides]
    if blocked:
        print("ERROR: gap(s) " + ", ".join(str(i) for i in blocked)
              + " cannot be cut (protected or too short).")
        return 2
    if plan["status"] != "ok" and not overrides:
        print(f"ERROR: this file has no cuttable silence (status: {plan['status']}).")
        return 2
    cuts = _merge_cuts([
        list(overrides[i]) if i in overrides else [n["cut_start"], n["cut_end"]]
        for i, n in zip(picks, picked)
    ])
    segs = keep_segments(duration, cuts)
    if not segs:
        print("ERROR: nothing would be left after cutting the selected gaps.")
        return 2

    cut_s = sum(b - a for a, b in cuts)
    keep_s = max(0.0, duration - cut_s)
    spec = output_spec(entry)
    src_ext = os.path.splitext(src)[1].lower()
    target = Path(src) if src_ext == spec["ext"] else Path(src).with_suffix(spec["ext"])
    if target != Path(src) and target.exists():
        print(f"ERROR: target already exists: {target}")
        return 2
    stem = Path(src).stem
    metadata = {"title": stem}

    print(f"File: {src}")
    edited_note = f" (edited: {', '.join(str(i) for i in sorted(overrides))})" if overrides else ""
    print(f"Selected gaps: {', '.join(str(i) for i in picks)}{edited_note} | cut {fmt_hms(cut_s)} | "
          f"duration {fmt_hms(duration)} -> {fmt_hms(keep_s)}")
    if getattr(args, "dry_run", False):
        if getattr(args, "delete_old", False):
            print(f"Would temporarily rename the old file to {unique_old_path(src)}, then delete it after verification.")
        else:
            print(f"Would keep the old file as: {unique_old_path(src)}")
        print(f"Would write the new file: {target} (title: {stem}; original artist/other metadata preserved)")
        print("Dry run only: nothing was modified.")
        return 0

    sel_plan = {
        "status": "ok", "duration": round(duration, 3), "notes": notes, "cuts": cuts,
        "cut_seconds": round(cut_s, 3), "keep_seconds": round(keep_s, 3),
        "speech_seconds": plan.get("speech_seconds", 0.0),
        "cut_pct": round(100.0 * cut_s / duration, 2) if duration else 0.0,
        "gaps_count": len(notes),
    }
    cut_args = SimpleNamespace(
        in_place=True, out_dir=None, overwrite=True, quality=args.quality,
        mode=args.mode, min_silence=args.min_silence, pad=args.pad,
        max_gap_peak_db=args.max_gap_peak_db,
    )
    # Only probe NVENC up front when exact video encoding is explicitly requested.
    encoder = resolve_encoder(args.encoder) if (spec["kind"] == "video" and args.mode == "exact") else None
    mode_label = args.mode if spec["kind"] in ("video", "mp3") else "exact (audio)"
    print(f"Mode: {mode_label}", flush=True)
    res = cut_one(entry, sel_plan, cut_args, encoder, target=target,
                  replace_mode="backup_old", metadata=metadata)
    if res.get("status") != "ok":
        err = res.get("error", res.get("status"))
        print(f"FAILED: {err}")
        append_log("cut_run.log", f"FAIL {src} (gaps {picks}): {err}")
        return 1
    backup = res.get("backup") or str(unique_old_path(src))
    print(f"OK in {res['elapsed']:.1f}s -> {target} ({res['out_size'] / 1e6:.1f} MB, "
          f"{fmt_hms(res['out_dur'])})")
    backup_note = f"backup {backup}"
    if getattr(args, "delete_old", False):
        bp = Path(backup)
        if bp.is_file() and os.path.normcase(os.path.abspath(backup)) != os.path.normcase(os.path.abspath(str(target))):
            try:
                bp.unlink()
                print(f"Old file deleted after verification: {backup}")
                backup_note = f"backup deleted ({backup})"
            except OSError as exc:
                print(f"[warn] could not delete backup {backup}: {exc}")
                backup_note = f"backup kept ({backup})"
        else:
            print(f"[warn] backup path unexpected or missing, nothing deleted: {backup}")
    else:
        print(f"Old file kept as: {backup}")
    print(f"Metadata: title={stem!r} (original artist/other metadata preserved)")
    append_log("cut_run.log",
               f"OK {src} -> {target} (selected gaps {picks}{edited_note}, {backup_note})")

    if not getattr(args, "no_rescan", False):
        print(f"Re-analyzing updated file: {target}", flush=True)
        new_entry = analyze_file(str(target), {"threshold": thr})
        if new_entry.get("ok"):
            save_cache_entry(new_entry)
            print(f"Updated analysis saved ({fmt_hms(new_entry['duration'])}).")
        else:
            print(f"[warn] could not analyze the updated file: {new_entry.get('error')}")
    if not getattr(args, "no_report", False):
        try:
            from st_report import generate_report
            stats = generate_report(args.min_silence, args.pad, args.max_gap_peak_db, thr,
                                    lang=getattr(args, "lang", "en"))
            print(f"Report rebuilt: {REPORTS_DIR / 'report.html'} ({stats['total_files']} files)")
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] report rebuild failed: {exc}")
    return 0
