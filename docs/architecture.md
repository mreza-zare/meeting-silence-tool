# Architecture

Status: current. Audience: contributors and coding agents. This document describes components, responsibilities, data flow, persisted state, dependencies, boundaries, and error behavior. Product rules live in [product.md](product.md), decision rationale in [decisions.md](decisions.md), and usage in [README](../README.md).

## Overview and Components

The tool is a local Python CLI (no network service or database) structured into five small modules, plus a thin PyQt5 desktop GUI and a tiny native Windows launcher. Persisted paths resolve relative to the tool directory (`APP_DIR = Path(__file__).resolve().parent` in `st_core.py`).

| Component | Responsibility |
|---|---|
| `silence_tool.py` | CLI entry point: `scan`, `report`, `cut`, `cut-gaps`; argument definitions (including `--lang {en,fa,ar}` and `--workers`), `parse_seconds`, `ProcessPoolExecutor` scheduling, cache validation, error tracking |
| `mcp_server.py` | Thin English MCP stdio server (`FastMCP` from `mcp` SDK) exposing 10 typed tools; read-only queries reuse `st_core` directly, while CLI commands run in isolated subprocesses (`stdin=DEVNULL`, captured output) so JSON-RPC stdio stays clean |
| `st_i18n.py` | Lightweight stdlib localization for `en` (default/primary), `fa`, and `ar`, plus `RTL`/`LTR` helpers shared by CLI reports and GUI |
| `st_core.py` | Constants and paths; media discovery (`discover`, `MEDIA_EXTS`, `is_old_backup`); time helpers (`parse_clock`, `fmt_clock_exact`); `probe_media` via `ffprobe`; Silero VAD ONNX analysis; cache and validation; `build_plan` and `keep_segments` |
| `st_report.py` | `collect_items`, plan generation from cache, writing `report.html` (in `--lang`), `silence_summary.csv`, `silence_intervals.csv`, and `report.json` |
| `st_cut.py` | Target resolution; `smart` cutting (direct `concat inpoint/outpoint` stream copy for video and MP3) and `exact` cutting (seek-in per kept segment + NVENC/x264/audio re-encode with matched bitrate); disk space guards; safe parallel batch execution for audio and NVENC `exact`; `ffprobe` verification; safe replacement; selective gap removal with manual `--ranges` (`parse_gap_ranges`, `_merge_cuts`), `<stem> - old.<ext>` backup, and `title` metadata (preserving `artist`/contributors and other tags); JSONL logging |
| `gui/app.py` | Thin PyQt5 GUI: folder selection and checkbox file list (via `st_core.discover`), running `silence_tool.py scan`, `cut-gaps` (queued with bounded concurrency and manual `_GapRangeDialog` overrides), and serialized `report` via `QProcess`, displaying/filtering `reports/report.json`, live `en`/`fa`/`ar` switching with `LTR`/`RTL` layout, dark/light theme toggle, gap playback (VLC with `:demux=avformat` for `.mp3` / default / `ffplay`), opening HTML report and `reports/` folder; no duplicated scan or cut logic |
| `gui/launcher.cs` → `MeetingSilenceTool.exe` | Small C# launcher locating `pythonw.exe` (with `python.exe` on `PATH` as final fallback) and starting `gui/app.py` without a console window; icon `app.ico`; English error dialogs. Rebuild from repo root: `csc /nologo /target:winexe /codepage:65001 /win32icon:app.ico /out:MeetingSilenceTool.exe /r:System.Windows.Forms.dll gui\launcher.cs` |
| `silero_vad.onnx` | Local Silero VAD model (offline) |
| `*.bat` | Convenience wrappers for CLI commands |

`reports/` (cache, reports, logs) and `output/` (default `--out` directory) are runtime outputs.

Documentation profile: **lightweight** (single-repo CLI with small modules and a thin GUI). No `docs/database.md` is needed because there is no database; persisted file rules are documented below. Separate per-module docs are omitted because each module is compact and covered here.

## Data Flow

### Scan

`scan` → resolve input paths from CLI arguments or `MEETING_SILENCE_ROOTS` (exit with usage hint if both are empty) → `discover` (`MEDIA_EXTS`, skip hidden/system folders and `is_old_backup` stems ending in ` - old` / ` - old2`, …, natural sort) → `os.stat` and `cache_valid` per file → `plan_workers` (auto default: one worker per physical core, capped by free RAM budget and pending files; largest files queued first) → worker processes lowered to `Below Normal` (`_init_worker`) → `analyze_file`:

1. `probe_media` (`ffprobe` JSON): duration (subtracting positive `format.start_time` on Matroska/WebM where duration reports end PTS), video/audio presence and codecs, dimensions, fps, bitrate, and audio properties. Missing audio stream fails only that file.
2. `analyze_audio`: `ffmpeg` decodes audio to 16 kHz mono `s16le` over a pipe (`stderr` captured via temp file); 512-sample (32 ms) windows with full hop (no striding) and 64-sample context feed the ONNX model. Non-zero `ffmpeg` exit code raises a per-file error so truncated decodes are never treated as trailing silence. Windows below `DEAD_DB = -65 dBFS` skip model execution and reset model state. Windows process in chunks of 256 (`chunk_windows`). A single reused 576-sample input buffer (`64 context + 512 window`) avoids per-window allocations with identical output.
3. Speech is flagged at `prob >= threshold`, merged with `CLOSE_GAP = 0.45 s`, and padded by `VAD_PAD = 0.15 s`. Intervals between speech runs are stored as `gaps` with mean/peak dB stats. Timeline length is `max(decoded_duration, ffprobe_duration)` so trailing silence is preserved.
4. Result (params, `speech_intervals`, `gaps`, `speech_seconds`, `noise_floor_db`, `dead_pct`, and media info) is written atomically to `reports/cache/<sha1(normcase(abspath(path)))[:16]>.json`.

Reports are rebuilt at most every 30 seconds during `scan` and once at the end. `cmd_report` picks the most common cached `vad_threshold` when entries differ. Per-file failures are recorded in `reports/scan_errors.json` and cleared if the file later succeeds. `cache_valid` checks `CACHE_VERSION`, `size`, `mtime` (0.01 s tolerance), `threshold`, and `dead_db`; `--force` bypasses it.

### Plans and Reports

`build_plan(entry, min_silence, pad, max_gap_peak_db)` collects `gaps` with length `>= min_silence` into `notes`. Each cut range is `[g0 + pad, g1 - pad]` (clamped to `0` / `duration` at file edges). If no speech exists (`speech_seconds < 0.05` or empty list), status is `no_speech` with no cuts; otherwise `ok` if any cuttable gap exists, else `no_silence`. `keep_segments` returns the complement of `cuts` with minimum gap `0.04 s`.

Reports are built from all `reports/cache/*.json`: `report.html` (rendered in `--lang`, default `en`), `silence_summary.csv` and `silence_intervals.csv` (`utf-8-sig`), and `report.json` (recording `params.lang`). `discovered = len(cache) + len(errors)`.

### Desktop GUI

`MeetingSilenceTool.exe` → locate `pythonw.exe` (`MEETING_SILENCE_PYTHONW`, common fixed install paths, `PATH`, then `python.exe` fallback) → launch `pythonw.exe -u gui\app.py` with `PYTHONUTF8=1` and `PYTHONIOENCODING=utf-8` in the tool folder. Missing Python or `gui\app.py` displays a Windows error dialog in English.

- **Scanning from GUI:** Selecting a folder runs `st_core.discover` on a background `QThread` (ignoring stale results if the folder changes quickly) and lists media files in **Files to scan** with checkboxes (all checked by default; **Select all** / **Select none**). Checked paths are written to a temp file and passed to `QProcess` running `pythonw -u silence_tool.py scan --min-silence <N>m --lang <lang> --paths-file <temp>` (temp file deleted on finish; `--workers` is omitted so CLI auto-sizes). Live output streams to **Run log** and progress parses `[i/n]`, `Discovered`, and `Already analyzed` lines. **Stop** terminates the process tree with `taskkill /PID <pid> /T /F`; cached files remain and `silence_tool.py report --lang <lang>` rebuilds the report. Switching languages updates labels and layout direction in place while preserving checked input files, selected report file, and ticked gaps.
- **Results and playback:** After each run, `reports/report.json` is reloaded. By default only `ok` files under the selected folder are shown; checkboxes toggle folder scoping and non-silent files. Clicking a file displays its `notes`; buttons open `report.html` and `reports/`. Each gap row has a **▶ Play** button that opens the file at `start`: `resolve_vlc` searches `VLC_PATH`/`MEETING_SILENCE_VLC`, `PATH`, Windows registry (`VideoLAN\VLC` and `App Paths\vlc.exe`), common install dirs, and `VLC` folders on fixed-drive roots (caching the resolved path while it exists) and launches `--start-time=<seconds>` (adding item-scoped `:demux=avformat` for `.mp3` files so VLC does not mis-seek via a mismatched first-frame bitrate). Without VLC, the OS default player opens from the start (status bar reports the seek timestamp); if that also fails, `ffplay` (`resolve_ffplay`: `FFPLAY`, `PATH`, or beside the resolved `ffmpeg`) runs with `-ss` before `-i` and `-autoexit`.
- **Selective gap removal from GUI:** The first column (**Select**) has checkboxes enabled only for `cut=true` gaps. Confirming enqueues `pythonw -u silence_tool.py cut-gaps <path> --gaps <i,j> --min-silence <s> --pad <s> --lang <lang> --no-report` (plus `--max-gap-peak-db` when present in `report.json`). A lightweight FIFO scheduler (`_cut_queue`, `_cut_jobs`) runs up to `min(2, physical_core_count())` concurrent jobs with at most **1 video** job active (avoiding single-NVMe contention and doubling peak video temp space), while letting audio+audio or video+audio run side by side without head-of-line blocking an audio job behind a waiting video. Duplicate enqueues for an active, queued, or pending-reload file are blocked. When a job succeeds, a single serialized `silence_tool.py report` process rebuilds reports (setting `_report_dirty` if another job finishes mid-rebuild), and `load_report(preserve_selection=True, skip_gaps_for=...)` keeps the user's selected file and ticked gaps on other files intact. Log lines are prefixed with `[filename]`, and **Stop** clears the queue and kills all active job/report process trees.
- **Scope and settings:** The GUI delegates all analysis and cutting to `silence_tool.py` (`scan` and `cut-gaps`). UI preferences (language, default `"en"`, theme, default `"dark"`, last folder, minimum silence, window geometry) are stored in `QSettings("MeetingSilenceTool", "MeetingSilenceTool")`, outside `reports/`.

### Cutting

`run_cut_command` loads cache entries, filters `--only`, builds plans, applies `--limit`, writes `reports/cut_plan.csv`, rejects any second source whose resolved target collides with an earlier entry, then splits remaining jobs into `audio` and `video` groups. In `--workers 0` (auto), audio jobs run via `ThreadPoolExecutor` up to `plan_workers` capped by disk space; `exact` NVENC video runs up to 2 concurrent jobs capped by RAM and disk space; `smart` video and `exact` x264 run sequentially (`1` worker). `--workers N` overrides concurrency manually up to job count. `resolve_encoder` caches a single boolean `_NVENC_OK` lazily so `nvenc_available()` runs at most once and `smart` runs skip the probe unless fallback occurs:

- **Target:** In-place uses `Path(src).with_suffix(spec.ext)` when the container extension changes, else `src`; `--out` uses `<out>\<drive letter>\<relative path>`. Temporary files include `cache_key(src)[:8]` so concurrent jobs never share temp names.
- **`smart` video and MP3:** For video, `get_keyframe_times` probes `format.start_time` and packet flags with `ffprobe` (no decode, normalized to zero-based times) → `plan_smart_segments` widens kept segments to safe keyframe boundaries and keeps the tested `ks + 0.001` start / `ke - 0.020` end offsets. For MP3 (`spec["kind"] == "mp3"`), frames (~24–26 ms) are independent sync points, so `keep_segments` feeds `concat` directly with exact `inpoint`/`outpoint` (no keyframe probe, `-map 0:a:0`, `-id3v2_version 3`). In both cases a single direct `concat` demuxer omits `inpoint` when `ks <= 0.001` and `outpoint` on the final EOF segment, writes without intermediate temp segment files (`+faststart` for MP4), and passes `src` as input `1` with `-map_metadata 1` so container metadata is preserved consistently with `exact`.
- **`exact` video, `--mode exact` MP3, and other audio:** When `len(segs) <= 24` and skipped silence `>= max(5.0, len(segs) * 4.0)` seconds, each kept segment is passed as `-ss s -t d -i src` directly into `concat` (CPU decode — faster and safer than CUDA with CPU `concat`), completely skipping decoding of long silent gaps. Otherwise it falls back to the single-input `trim/atrim` filter graph. Video encodes with NVENC or x264 + `AAC 160k`; audio uses LAME (MP3), AAC (`.m4a`), WAV, FLAC, or Opus, matching the nearest standard bitrate in `32..192k` (`_match_audio_bitrate_k`) so low-bitrate sources are not inflated.
- **Verification (`verify_output`):** Size > 10,000 bytes, expected video/audio streams present, and duration error `<= max(1.5, min(8.0, expected * 0.002 + 1.0))` seconds. Only then does `os.replace(tmp, target)` run.
- **Post-cut:** In-place cuts move the old cache to `reports/cache/cut_done`, delete the old file if the extension changed, append JSONL records to `reports/logs/cut_log.jsonl` (guarded by `_LOG_LOCK`), log to `cut_run.log`, and rebuild the report.
- **`cut-gaps`:** `run_cut_gaps_command` validates the source file and cache (`cache_valid` using the cached threshold; missing/stale cache exits `2`), builds the plan with `--min-silence`/`--pad`/`--max-gap-peak-db`, validates `--gaps` via `parse_gap_indices`, applies any manual `--ranges` overrides (`parse_gap_ranges`, allowing overrides on formerly protected/too-short gaps while clamping/checking bounds and minimum `0.2 s` length), merges overlapping ranges (`_merge_cuts`), and passes only selected cuts to `cut_one` with `replace_mode="backup_old"` and `metadata={"title": stem}` (original `artist`/contributors and other tags are preserved via `-map_metadata`). `_install_output` renames the original to `unique_old_path(src)` (`<stem> - old.<ext>`, ` - old2`, …) before moving the verified temp output into place (rolling back if the second move fails). The old cache retires to `cache/cut_done`, the updated file is re-analyzed (unless `--no-rescan`), and the report is rebuilt in `--lang` (unless `--no-report`, used by the GUI queue to serialize report writes).

## Persisted State

- `reports/cache/*.json`: Analysis caches keyed by the first 16 hex chars of SHA1 of `normcase(abspath(path))`. Written atomically via `.tmp` + `os.replace`.
- `reports/cache/cut_done/*.json`: Retired caches of files cut in-place.
- `reports/report.html`, `report.json`, `silence_summary.csv`, `silence_intervals.csv`, `scan_errors.json`, `cut_plan.csv`, `logs/scan.log`, `logs/cut_log.jsonl`, `logs/cut_run.log`.
- `output/` (default `--out` root).
- `<stem> - old.<ext>` (` - old2`, …) backups sit beside the user's media files with the original extension preserved; directory walks in `discover` ignore them via `is_old_backup` (explicit single-file paths passed to `discover` remain allowed).
- GUI settings (language, last folder, min silence, geometry) live in Windows `QSettings`.

These files are the entire application state; there is no database or cross-process lock (concurrent `scan`/`cut` processes are unsupported).

## Dependencies and Integrations

- Python 3.10+ (tested on 3.14), `numpy`, `onnxruntime` (CPU, 1 thread per worker, lazy session), local `silero_vad.onnx` (offline).
- Resource detection in `plan_workers` uses only stdlib: `ctypes` (`GetLogicalProcessorInformation`, `GlobalMemoryStatusEx`) on Windows and `/proc` on Linux (`psutil` optional on macOS). Constants: `WORKER_MEM_MB = 300`, reserve `max(768 MB, 15% of total RAM)`.
- `PyQt5` 5.15 for the GUI; native launcher compiled with Windows .NET `csc.exe`.
- `ffmpeg`/`ffprobe`: `find_bin` checks `FFMPEG`/`FFPROBE` env vars, `shutil.which`, and common install paths (`D:\Shotcut`, Chocolatey, `C:\ffmpeg\bin`).
- Playback: VLC (preferred; env vars, `PATH`, registry, common dirs, fixed-drive roots), OS default player, or `ffplay` beside `ffmpeg`.
- NVENC: `nvenc_available()` runs a tiny test encode lazily when `exact` video encoding is needed.
- No external APIs or network calls exist.

## Boundaries and Error Behavior

- **Disk space (`smart`):** Target drive needs `tmp_need = 1.03 × size + 250 MB` for the output copy (direct `concat` eliminates intermediate segment files). Insufficient space falls back to `exact`. In `exact`, insufficient space (`< 1.15 × est_out + 200 MB`) fails only that file while others continue; automatic cut parallelism caps concurrent jobs by the same formula plus a 350 MB reserve per drive.
- **`smart` fallback triggers:** Keyframe probe failure, unsuitable keyframes (`plan_smart_segments` returns `None` or `smart_total >= duration - 0.5 × planned_cut`), insufficient space, direct `concat` error, or verification failure. Temporary files (`.concat.txt`, `.cutting`, `.filter.txt`) are removed in `finally`.
- **In-place and `--out` safety:** Both `smart` and `exact` refuse to overwrite an existing target in `--out` without `--overwrite`, or an existing differently-extended target in `--in-place` (`replace_mode is None`). Replacement happens only after `verify_output` passes via `os.replace`; errors leave originals untouched.
- **`cut-gaps` errors:** Missing file, missing/stale cache, invalid/protected/too-short gap index, no gaps under current settings, low disk space, ffmpeg or verification failure exit non-zero without altering the original or creating a backup. Killing the process tree before install leaves the original intact; killing between rename and install leaves the original intact under `<stem> - old.<ext>`.
- **GUI safety:** Controls (`scan`, file list, checkboxes, `remove_gaps_btn`, `lang_combo`) are disabled while a child process runs. Stopping or closing (after confirmation) kills the child tree and preserves completed caches.
- **Scan errors:** Per-file probe/decode failures are logged and scanning continues; missing `silero_vad.onnx` exits `2`; Ctrl+C preserves completed caches. ETA is byte-weighted since largest files start first.
- **Known limits:** `cache_valid` checks size, `mtime`, and parameters rather than content hashes; `--out` creates missing directories without pre-reserving cumulative output space; `cut` orders files by `natural_key(path)`.
