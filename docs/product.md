# Product

Status: current. Audience: users and anyone changing tool behavior. This document defines product goals, observable rules, and limitations; technical structure is in [architecture.md](architecture.md), decisions in [decisions.md](decisions.md), and usage/setup in [README](../README.md).

## Goal and Users

A Windows desktop and CLI tool for recorded Google Meet sessions and common audio/video files (MP4/MKV/MP3/AAC, etc.), supporting **English (`en`, primary and default)**, **Persian (`fa`)**, and **Arabic (`ar`)**. Manually finding and removing very long no-speech stretches (default ≥ 5 minutes) takes hours; this tool automates it reliably, resumable across interruptions, and with minimal resource impact. Everyday users can work entirely through the desktop GUI (`MeetingSilenceTool.exe`) and switch languages live.

## Capabilities (Current State)

- **Desktop GUI (`MeetingSilenceTool.exe`):** Folder picker (or drag-and-drop), checkbox list of scannable files (all checked by default, with **Select all** / **Select none**), live **Language** switcher (`English` / `فارسی` / `العربية` with automatic `LTR`/`RTL` layout), **Dark/Light** theme toggle (default **Dark**), minimum-silence control, running `scan` on checked files with live progress/stop/resume, results summary and per-file gap table with folder and non-silent filters, **▶ Play** button per gap to launch playback from its start timestamp (VLC preferred), **checkbox selection, manual cut-range editing, and queued selective removal of chosen gaps** for video and audio files (confirm dialog, up to 2 concurrent jobs with max 1 video, `<stem> - old.<ext>` backup, original filename kept, `title` metadata set, original `artist`/contributors preserved, serialized report update), and shortcuts to open the HTML report and `reports/` folder. All outputs share the central `reports/` directory.
- **Scan (`scan`):** Recursive media discovery from given paths (or `MEETING_SILENCE_ROOTS`); local Silero VAD speech detection; automatic worker sizing from physical CPU cores, free RAM, and pending files (overridable via `--workers N`); per-file JSON cache; periodic report rebuilds; resumable after interruption.
- **Report (`report` and end of `scan`):** `reports/report.html` generated in `--lang` (`en` LTR default, `fa`/`ar` RTL) with search, status filters, and expandable gap tables; `silence_summary.csv`, `silence_intervals.csv` (UTF-8 with BOM for Excel), and `report.json`.
- **Batch cut (`cut`):** Dry-run preview (`--dry-run`) showing files, estimated duration/size, and disk space (`reports/cut_plan.csv`); in-place replacement (`--in-place`) or exporting with preserved folder structure (`--out`); `ffprobe` verification before install; logging in `reports/logs/cut_log.jsonl`.
- **Selective gap removal (`cut-gaps`):** Removes only the 1-based gap numbers from a single scanned file (video or audio, e.g., `--gaps 1,3`), with optional manual start/end overrides via `--ranges "1=START-END,..."`; keeps the untouched original in the same format as `<stem> - old.<ext>` (` - old2`, ` - old3`, …) in the same folder; writes the new file with the original name and `title` set to the filename stem (preserving original `artist`/contributors and other metadata); re-analyzes the new file and rebuilds the report (skippable via `--no-rescan`); records `backup` and `metadata` in `cut_log.jsonl`.
- **Video cut modes:** `smart` (default) performs lossless keyframe-aligned stream copy via direct `concat`; `exact` re-encodes with NVENC or x264.
- **Audio files:** MP3 defaults to lossless frame-level stream copy in `smart` mode (falling back to `exact` if needed); other formats (AAC → `.m4a`, etc.) and `--mode exact` re-encode at the nearest standard bitrate (up to `192k`) to avoid inflating low-bitrate speech files.
- **MCP server (`mcp_server.py`):** English stdio MCP server exposing 10 tools (`get_status`, `discover_media`, `scan_media`, `rebuild_report`, `list_results`, `get_file_gaps`, `preview_cut`, `cut_silence`, `cut_gaps` with optional `ranges` overrides, `get_logs`) for AI agents, with safe dry-run defaults on mutating cut tools (`confirm=False` / `dry_run=True`).
- **Quick-run scripts:** `1_scan_all.bat` (scan), `2_cut_preview.bat` (dry-run), `3_cut_inplace.bat` (in-place cut with confirmation).

## Core Workflows

1. Choose a folder in the GUI → **Start scan** → review **Results** (or open `reports/report.html`); optionally check gaps and click **Remove selected gaps**, or run batch cutting from the CLI.
2. Run `scan` from the CLI → review `reports/report.html` → preview with `cut --dry-run` → cut with `--in-place`, `--out`, or `cut-gaps`.
3. Re-running `scan` analyzes only new or changed files (cache validity checks path, size, `mtime`, VAD threshold, `DEAD_DB`, and `CACHE_VERSION`). `<stem> - old.<ext>` backup files keep their extension and are skipped during directory discovery.
4. After an in-place batch cut, caches of cut files move to `reports/cache/cut_done` and the report is rebuilt; after `cut-gaps`, the new file is re-analyzed and replaces the previous entry in the report.

## Observable Rules

- A no-speech gap is reported/cut when its length is **≥ `--min-silence`** (default: 300 s / 5 min, inclusive). In the GUI, minutes are configured from 1 to 1440.
- The report store is central: every cached file in `reports/cache` appears in reports; the GUI filters to the selected folder by default unless **Selected folder only** is unchecked.
- Speech boundaries: Silero VAD with default threshold `0.5`; speech runs separated by `< 0.45 s` are merged and padded by `0.15 s`. During cutting, `--pad` (default `0.4 s`) is preserved on each side of speech; gaps touching the start/end of a file cut all the way to `0` / `duration`.
- A gap is cuttable only if its cuttable length is `>= 0.2 s`. If `--max-gap-peak-db` is set, gaps whose peak level exceeds that threshold are marked protected and never cut (off by default).
- Files with no detectable speech (`no_speech`) are never cut automatically.
- Scanning auto-sizes resources by default: up to one worker per physical CPU core, capped by free RAM (reserving headroom for the OS), running at `Below Normal` priority, largest files first. VAD runs on CPU; GPU is used only for `exact` video encoding (`h264_nvenc`).
- In `smart` mode: a few extra seconds (typically ~1 GOP ≈ 4 s per boundary in Meet recordings) may remain around speech to guarantee no speech is lost; the extra margin is printed. Direct `concat` requires temporary space roughly equal to the output file size (~1× source). If keyframes are unsuitable, half or more of planned silence would remain, or disk space is insufficient, that file automatically falls back to `exact`.
- In `exact` mode and audio files: long silent gaps are skipped without decoding (direct `-ss`/`-t` per kept segment when segment count is reasonable and skipped silence is significant). In batch `cut` (`--workers 0` default), audio runs in parallel up to physical cores, `exact` NVENC video runs up to 2 concurrent jobs, and `smart`/`x264` stay sequential — all capped by free disk space and RAM.
- In `exact` mode: video encodes with `h264_nvenc` (`-preset p5 -tune hq -rc vbr -cq 21 -b:v 0 -maxrate 6M -bufsize 12M`) when available, or `libx264 -preset veryfast -crf 21`; audio encodes with `AAC 160k`.
- In `--out` mode, existing targets are skipped unless `--overwrite` is given; target path is `<out>\<drive letter>\<relative path>`.
- In-place extension changes (e.g., `.aac` → `.m4a`, `.mov` → `.mp4`) delete the original only after the output is verified and moved into place.
- In `cut-gaps`, only checked cuttable gaps (`cut=true`) — or gaps given explicit manual `--ranges` overrides (`0 <= start < end <= duration`, length `>= 0.2 s`, overlapping cuts merged) — are removed; all other silence gaps remain intact. Before replacement, the original moves to `<stem> - old.<ext>` (or `<stem> - old2.<ext>`, `<stem> - old3.<ext>`, …) keeping its original extension, and the new file keeps the original name (changing extension only when the container requires it, e.g., `.aac` → `.m4a`, `.mov`/`.webm` → `.mp4`). `title` metadata is set to the original filename stem while original `artist`/contributors and other metadata are preserved. Missing/stale cache, invalid or blocked gap numbers, insufficient disk space, or failed verification abort without altering the original. ` - old` backups are never auto-deleted and are ignored on subsequent directory scans.

## Limitations and Open Items

- A lightweight stdlib smoke suite lives in `tests/test_smoke.py`; broader long-recording and visual checks remain manual (see [README](../README.md)).
- Scan duration depends on total media length and hardware; large archives can take several hours on CPU.
- In `smart` mode, output size can stay close to the source size (static silent frames use very little bitrate); duration-based size estimates do not apply.
- `exact` mode is much slower than `smart` because it re-encodes the kept video.
- Audio outputs other than `smart` MP3 are re-encoded (AAC/M4A and other supported formats, or MP3 under `--mode exact`).
- The GUI covers scanning, reporting, playback, and single-file selective gap removal; batch cutting and advanced flags (`--out`, `--limit`, `--overwrite`, forcing `--mode exact` on video) remain CLI-only. There is no built-in scheduler, and running two `scan`/`cut` processes concurrently is unsupported. CLI console output and CSV headers remain English-only regardless of `--lang`.
- Exact-timestamp playback requires VLC (preferred) or `ffplay` (last resort); without VLC the OS default player starts from the beginning and the status bar shows the timestamp to seek to.
- The GUI depends on a local Python + PyQt5 installation (`MeetingSilenceTool.exe` is a lightweight native launcher, not a bundled standalone binary).
