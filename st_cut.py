#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cut long silent sections out of media files (re-encode video with NVENC/x264, audio with lame/aac)."""
from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from st_core import (
    CACHE_DIR,
    CUT_DONE_DIR,
    LOGS_DIR,
    OUTPUT_DIR,
    REPORTS_DIR,
    append_log,
    build_plan,
    cache_path_for,
    ensure_dirs,
    find_bin,
    fmt_hms,
    keep_segments,
    load_all_cache,
    natural_key,
    probe_media,
    read_json,
    split_root,
    write_json,
)


def append_cut_log(record: dict) -> None:
    """Append one JSON object per line (valid JSONL, timestamp is inside the record)."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOGS_DIR / "cut_log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def nvenc_available() -> bool:
    try:
        r = subprocess.run(
            [find_bin("ffmpeg"), "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "color=c=black:s=256x144:r=24:d=0.3",
             "-c:v", "h264_nvenc", "-preset", "p1", "-f", "null", "-"],
            capture_output=True, timeout=90,
        )
        return r.returncode == 0
    except Exception:
        return False


def resolve_encoder(pref: str) -> str:
    if pref == "x264":
        return "x264"
    if pref == "nvenc":
        return "nvenc" if nvenc_available() else "x264"
    return "nvenc" if nvenc_available() else "x264"


def output_spec(entry: dict) -> dict:
    src_ext = os.path.splitext(entry["path"])[1].lower()
    if entry.get("has_video"):
        ext = ".mkv" if src_ext == ".mkv" else ".mp4"
        return {"ext": ext, "kind": "video"}
    br = int(entry.get("audio_bitrate") or 0)
    abr = 192 if br >= 160000 else 160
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


def run_ffmpeg(cmd: list[str], total_s: float, label: str = "") -> tuple[int, str]:
    err_file = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=err_file,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    tty = sys.stdout.isatty()
    last_print = 0.0
    speed = ""
    cur_us = 0
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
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


def _fixed_drive_roots() -> list[Path]:
    roots = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = Path(f"{letter}:\\")
        try:
            if root.exists():
                roots.append(root)
        except OSError:
            pass
    return roots


def _best_alt_scratch_free(target_path, exclude_drive: str | None = None) -> int:
    """Largest free space on a drive other than the target drive (for temporary segments)."""
    td = (exclude_drive or _drive_of(target_path)).upper()
    best = 0
    seen = set()
    for root in _fixed_drive_roots() + [Path(tempfile.gettempdir())]:
        d = _drive_of(root)
        if d == td or d in seen:
            continue
        seen.add(d)
        best = max(best, _free_bytes(root))
    return best


def cut_one_exact(entry: dict, plan: dict, args, encoder: str) -> dict:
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

    if args.in_place:
        src_ext = os.path.splitext(src)[1].lower()
        target = Path(src).with_suffix(spec["ext"]) if spec["ext"] != src_ext else Path(src)
        if target != Path(src) and target.exists():
            return {"status": "fail", "error": f"target already exists: {target}"}
    else:
        target = mirrored_target(src, str(args.out_dir), spec["ext"])
        if target.exists() and not args.overwrite:
            return {"status": "skip_existing", "target": str(target)}

    free = _free_bytes(target.parent)
    if free < est_out * 1.15 + 200 * 1024 * 1024:
        return {"status": "fail", "error": (
            f"not enough free space near target: need about {est_out / 1e6:.0f} MB (+ margin), "
            f"free {free / 1e6:.0f} MB"
        )}

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.stem}.cutting{spec['ext']}"
    filter_tmp = target.parent / f".{target.stem}.filter.txt"
    started = time.time()
    try:
        filter_tmp.write_text(build_filter(segs, spec["kind"] == "video"), encoding="ascii")
        cmd = [
            find_bin("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostats", "-nostdin", "-y",
            "-progress", "pipe:1", "-i", src,
            "-filter_complex_script", str(filter_tmp),
        ]
        if spec["kind"] == "video":
            cmd += ["-map", "[vout]", "-map", "[aout]"]
        else:
            cmd += ["-map", "[aout]"]
        cmd += ["-map_metadata", "0", "-map_chapters", "-1"]
        cmd += encode_args(spec, encoder, args.quality)
        if spec["ext"] in (".mp4", ".m4a", ".mov"):
            cmd += ["-movflags", "+faststart"]
        elif spec["ext"] == ".mkv":
            cmd += ["-f", "matroska"]
        cmd += [str(tmp)]

        rc, err_text = run_ffmpeg(cmd, expected_keep, label=target.name[:40])
        if rc != 0:
            tail = "\n".join(err_text.splitlines()[-4:])
            return {"status": "fail", "error": f"ffmpeg failed (rc={rc}): {tail}"}
        if not tmp.is_file():
            return {"status": "fail", "error": "ffmpeg reported success but output file is missing"}
        ok, msg, out_dur = verify_output(tmp, expected_keep, spec["kind"] == "video")
        if not ok:
            return {"status": "fail", "error": f"verification failed: {msg}"}

        out_size = tmp.stat().st_size
        os.replace(tmp, target)
        if args.in_place and Path(src) != target:
            # e.g. .aac -> .m4a: the original file has a different extension
            try:
                os.remove(src)
            except OSError:
                pass
        if args.in_place:
            cpath = cache_path_for(src)
            if cpath.is_file():
                CUT_DONE_DIR.mkdir(parents=True, exist_ok=True)
                dst = CUT_DONE_DIR / cpath.name
                try:
                    os.replace(cpath, dst)
                except OSError:
                    pass
        elapsed = time.time() - started
        record = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": "in_place" if args.in_place else "out_dir",
            "source": src,
            "target": str(target),
            "duration_before": duration,
            "duration_after": round(expected_keep, 3),
            "cut_seconds": plan["cut_seconds"],
            "size_before": src_size,
            "size_after": out_size,
            "gaps_cut": len(plan["cuts"]),
            "segments_kept": len(segs),
            "encoder": encoder if spec["kind"] == "video" else "audio",
            "quality": args.quality,
            "min_silence": args.min_silence,
            "pad": args.pad,
            "elapsed_sec": round(elapsed, 1),
            "out_duration_probe": round(out_dur, 3),
        }
        append_cut_log(record)
        return {
            "status": "ok", "target": str(target), "out_dur": out_dur, "out_size": out_size,
            "elapsed": elapsed, "expected_keep": expected_keep,
        }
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
    """Return sorted video keyframe timestamps (seconds) using ffprobe packet flags (no decoding)."""
    r = subprocess.run(
        [find_bin("ffprobe"), "-v", "error", "-select_streams", "v:0",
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
            times.append(float(t))
        except ValueError:
            continue
    times.sort()
    out = []
    for t in times:
        if t < 0:
            continue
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


def _segment_list_text(seg_paths) -> str:
    lines = []
    for p in seg_paths:
        pp = str(p).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{pp}'")
    return "\n".join(lines) + "\n"


def cut_one_smart(entry: dict, plan: dict, args, spec: dict, target: Path) -> dict:
    """Lossless stream-copy cut aligned to video keyframes (fast, no generation loss)."""
    if not args.in_place and target.exists() and not args.overwrite:
        return {"status": "skip_existing", "target": str(target)}
    src = entry["path"]
    if args.in_place and target != Path(src) and target.exists():
        return {"status": "fail", "error": f"target already exists: {target}"}
    duration = float(entry["duration"])
    segs = keep_segments(duration, plan["cuts"])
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
    src_size = os.path.getsize(src)
    # Stream copy keeps a subset of the original packets. The silent gaps are
    # often static screen footage with a very low bitrate, so the output can be
    # almost as large as the source. The target drive needs room for the final
    # output copy (~1x source). Temporary MKV segments are kept in the same
    # folder when there is room; otherwise they are placed on another drive.
    target_free = _free_bytes(target.parent)
    seg_need = int(src_size * 1.02) + 200 * 1024 * 1024
    tmp_need = int(src_size * 1.03) + 250 * 1024 * 1024
    if target_free < tmp_need:
        return {"status": "fallback", "error": (
            f"not enough free space for the lossless output copy (need about {tmp_need / 1e6:.0f} MB, "
            f"free {target_free / 1e6:.0f} MB); using re-encode instead"
        )}
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch_root = None
    workdir = None
    if target_free >= seg_need + tmp_need:
        workdir = Path(tempfile.mkdtemp(prefix=".cut_", dir=str(target.parent)))
    else:
        td = _drive_of(target)
        cands = []
        seen_drives = set()
        for root in _fixed_drive_roots():
            d = _drive_of(root)
            if d == td or d in seen_drives:
                continue
            seen_drives.add(d)
            f = _free_bytes(root)
            if f >= seg_need:
                cands.append((f, root / ".meeting-silence-scratch"))
        tdir = Path(tempfile.gettempdir())
        if _drive_of(tdir) != td and _drive_of(tdir) not in seen_drives:
            f = _free_bytes(tdir)
            if f >= seg_need:
                cands.append((f, tdir / "meeting-silence-scratch"))
        cands.sort(key=lambda x: -x[0])
        for _f, sroot in cands:
            try:
                sroot.mkdir(parents=True, exist_ok=True)
                wd = Path(tempfile.mkdtemp(prefix=".cut_", dir=str(sroot)))
                workdir, scratch_root = wd, sroot
                break
            except OSError:
                continue
        if workdir is None:
            return {"status": "fallback", "error": (
                f"not enough temp space for lossless segments on any other drive (need about {seg_need / 1e6:.0f} MB); "
                "using re-encode instead"
            )}
    tmp_out = target.parent / f".{target.stem}.cutting{spec['ext']}"
    print(f"  smart copy: {len(smart)} segment(s), temp segments: "
          f"{'other drive (' + str(scratch_root) + ')' if scratch_root is not None else 'same folder'}")
    started = time.time()
    try:
        seg_paths = []
        for i, (ks, ke) in enumerate(smart, 1):
            seg_dur = ke - ks
            seg_path = workdir / f"seg_{i:04d}.mkv"
            # Seek 1 ms AFTER the keyframe timestamp (never before: ffmpeg would
            # fall back to the previous keyframe and include a whole extra GOP).
            ss_arg = max(0.0, ks) + 0.001
            # Stop 20 ms before the next keyframe so the next keyframe and an
            # extra trailing audio packet are not included.
            seg_t = max(0.01, seg_dur - 0.020)
            cmd = [
                find_bin("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostats", "-nostdin", "-y",
                "-ss", f"{ss_arg:.6f}", "-i", src,
                "-t", f"{seg_t:.6f}",
                "-map", "0:v:0", "-map", "0:a:0?",
                "-c", "copy", "-map_metadata", "-1", "-map_chapters", "-1",
                "-avoid_negative_ts", "make_zero", "-f", "matroska", str(seg_path),
            ]
            r = subprocess.run(cmd, capture_output=True, timeout=1800)
            if r.returncode != 0 or not seg_path.is_file() or seg_path.stat().st_size < 1024:
                err = r.stderr.decode("utf-8", "replace").strip().splitlines()
                return {"status": "fallback", "error": f"segment copy failed: {err[-1] if err else 'rc=' + str(r.returncode)}"}
            seg_paths.append(seg_path)

        list_path = workdir / "list.txt"
        list_path.write_text(_segment_list_text(seg_paths), encoding="utf-8")
        cmd = [
            find_bin("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostats", "-nostdin", "-y",
            "-f", "concat", "-safe", "0", "-i", str(list_path),
            "-map", "0:v:0?", "-map", "0:a:0?",
            "-c", "copy", "-map_metadata", "-1", "-map_chapters", "-1",
        ]
        if spec["ext"] in (".mp4", ".m4a", ".mov"):
            cmd += ["-movflags", "+faststart"]
        elif spec["ext"] == ".mkv":
            cmd += ["-f", "matroska"]
        cmd += [str(tmp_out)]
        r = subprocess.run(cmd, capture_output=True, timeout=3600)
        if r.returncode != 0 or not tmp_out.is_file():
            err = r.stderr.decode("utf-8", "replace").strip().splitlines()
            return {"status": "fallback", "error": f"concat failed: {err[-1] if err else 'rc=' + str(r.returncode)}"}
        ok, msg, out_dur = verify_output(tmp_out, smart_total, True)
        if not ok:
            return {"status": "fallback", "error": f"verification failed: {msg}"}
        out_size = tmp_out.stat().st_size
        os.replace(tmp_out, target)
        if args.in_place and Path(src) != target:
            # container extension changed (e.g. .mov -> .mp4); remove the old file
            try:
                os.remove(src)
            except OSError:
                pass
        if args.in_place:
            cpath = cache_path_for(src)
            if cpath.is_file():
                CUT_DONE_DIR.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(cpath, CUT_DONE_DIR / cpath.name)
                except OSError:
                    pass
        elapsed = time.time() - started
        record = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": ("in_place" if args.in_place else "out_dir") + "+smart_copy",
            "source": src,
            "target": str(target),
            "duration_before": duration,
            "duration_after": round(smart_total, 3),
            "cut_seconds": round(duration - smart_total, 3),
            "planned_cut_seconds": plan["cut_seconds"],
            "size_before": src_size,
            "size_after": out_size,
            "gaps_cut": len(plan["cuts"]),
            "segments_kept": len(smart),
            "segments_temp": "other_drive" if scratch_root is not None else "same_folder",
            "encoder": "copy",
            "quality": None,
            "min_silence": args.min_silence,
            "pad": args.pad,
            "elapsed_sec": round(elapsed, 1),
            "out_duration_probe": round(out_dur, 3),
        }
        append_cut_log(record)
        return {
            "status": "ok", "target": str(target), "out_dur": out_dur, "out_size": out_size,
            "elapsed": elapsed, "expected_keep": smart_total, "smart": True,
            "extra_kept": round(smart_total - plan["keep_seconds"], 2),
        }
    finally:
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)
        if scratch_root is not None:
            try:
                scratch_root.rmdir()
            except OSError:
                pass
        try:
            if tmp_out.exists():
                tmp_out.unlink()
        except OSError:
            pass


def cut_one(entry: dict, plan: dict, args, encoder: str) -> dict:
    spec, target = _task_target(entry, args)
    if getattr(args, "mode", "smart") == "smart" and spec["kind"] == "video":
        res = cut_one_smart(entry, plan, args, spec, target)
        if res.get("status") != "fallback":
            return res
        print(f"  [smart copy unavailable -> exact re-encode] {res.get('error')}")
    return cut_one_exact(entry, plan, args, encoder)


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
    entries.sort(key=lambda e: natural_key(e["path"]))

    statuses = Counter()
    all_plans = []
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
        factor = 1.25 if spec["kind"] == "video" else 1.08
        est_out = int(src_size * (expected_keep / max(float(e["duration"]), 1.0)) * factor)
        all_plans.append({
            "entry": e, "plan": plan, "spec": spec, "target": target,
            "segs": segs, "expected_keep": expected_keep, "est_out": est_out,
            "src_size": src_size,
        })

    mode_pref = getattr(args, "mode", "smart")
    for p in all_plans:
        # Smart stream copy of video keeps a subset of the original packets; silent
        # screen footage is cheap, so the output can be nearly as large as the source.
        if p["spec"]["kind"] == "video" and mode_pref == "smart":
            p["est_out"] = int(p["src_size"] * 1.01)
            p["est_kind"] = "copy<=src"
        else:
            factor = 1.25 if p["spec"]["kind"] == "video" else 1.08
            p["est_out"] = int(p["src_size"] * (p["expected_keep"] / max(float(p["entry"]["duration"]), 1.0)) * factor)
            p["est_kind"] = "reencode"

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
        alt_free = _best_alt_scratch_free(args.out_dir)
        seg_need = 1.02 * max_smart + 250 * MB if smart_ps else 0
        warn = free < need_total or (smart_ps and alt_free < seg_need and free < est_total + temp_need + seg_need)
        print(f"Free space at output: {free / 1e9:.1f} GB | estimated outputs {est_total / 1e9:.2f} GB + temp ~{temp_need / 1e9:.2f} GB"
              f" = peak ~{need_total / 1e9:.2f} GB" + ("  [WARNING: might not be enough; files that do not fit fall back to re-encode or fail]" if warn else ""))
        if smart_ps:
            print(f"Lossless copy needs temp segments up to ~{seg_need / 1e9:.2f} GB "
                  f"(largest free space on another drive: {alt_free / 1e9:.1f} GB)")
    else:
        drives = sorted({os.path.splitdrive(p["entry"]["path"])[0] for p in all_plans})
        for d in drives:
            ps = [p for p in all_plans if os.path.splitdrive(p["entry"]["path"])[0] == d]
            smart_ps = [p for p in ps if p["est_kind"] == "copy<=src"]
            other_ps = [p for p in ps if p["est_kind"] != "copy<=src"]
            max_smart = max([p["est_out"] for p in smart_ps] + [0])
            max_other = max([p["est_out"] for p in other_ps] + [0])
            temp_need = max(1.05 * max_smart, 1.2 * max_other) + 350 * MB
            seg_need = 1.02 * max_smart + 250 * MB if smart_ps else 0
            free = _free_bytes(Path(d + chr(92)))
            alt_free = _best_alt_scratch_free(Path(d + chr(92)))
            warn = free < temp_need or (smart_ps and alt_free < seg_need and free < temp_need + seg_need)
            msg = f"Free space on {d}\\: {free / 1e9:.1f} GB | max single-file temp on this drive ~{temp_need / 1e9:.2f} GB"
            if smart_ps:
                msg += f" | lossless segments up to ~{seg_need / 1e9:.2f} GB (other drives free: {alt_free / 1e9:.1f} GB)"
            print(msg + ("  [WARNING: some files may fall back to re-encode or fail]" if warn else ""))

    # write cut plan csv
    plan_csv = REPORTS_DIR / "cut_plan.csv"
    with open(plan_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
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

    has_video = any(p["spec"]["kind"] == "video" for p in all_plans)
    encoder = resolve_encoder(args.encoder) if has_video else "x264"
    mode = getattr(args, "mode", "smart")
    if has_video:
        if mode == "smart":
            print("Video mode: smart lossless stream copy (no re-encode, cuts aligned to keyframes; "
                  f"fallback encoder {'h264_nvenc' if encoder == 'nvenc' else 'libx264'})")
        else:
            print(f"Video mode: exact re-encode | encoder {'h264_nvenc (GPU)' if encoder == 'nvenc' else 'libx264 (CPU)'} "
                  f"| quality {args.quality}")

    ok_count = 0
    skip_existing = 0
    failures = []
    t_all = time.time()
    for i, p in enumerate(all_plans, 1):
        e, plan = p["entry"], p["plan"]
        print(f"[{i}/{len(all_plans)}] {e['path']}", flush=True)
        try:
            res = cut_one(e, plan, args, encoder)
        except Exception as exc:  # noqa: BLE001
            res = {"status": "fail", "error": f"{type(exc).__name__}: {exc}"}
        st = res.get("status")
        if st == "ok":
            ok_count += 1
            suffix = ""
            if res.get("smart") and res.get("extra_kept"):
                suffix = f", +{res['extra_kept']:.1f}s keyframe margin kept"
            print(f"  OK in {res['elapsed']:.1f}s -> {res['target']} "
                  f"({res['out_size'] / 1e6:.1f} MB, {fmt_hms(res['out_dur'])}{suffix})")
            append_log("cut_run.log", f"OK {e['path']} -> {res['target']} ({res['elapsed']:.1f}s)")
        elif st == "skip_existing":
            skip_existing += 1
            print(f"  skipped (output exists): {res.get('target')}")
        else:
            failures.append((e["path"], res.get("error", "unknown error")))
            print(f"  FAILED: {res.get('error')}")
            append_log("cut_run.log", f"FAIL {e['path']}: {res.get('error')}")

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
            stats = generate_report(args.min_silence, args.pad, args.max_gap_peak_db, vad_threshold=thr)
            print(f"Report rebuilt: {stats['total_files']} files remain in report.")
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] could not rebuild report: {exc}")
    return 1 if failures else 0
