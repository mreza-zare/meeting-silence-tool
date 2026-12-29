# Meeting Silence Tool

This tool analyzes recorded meeting audio and video files (such as Google Meet recordings), finds sections with **5 minutes or more of no speech**, records them in an interactive report, and cuts those sections out automatically — or lets you pick and remove only specific gaps from a single video or audio file (such as MP4 or MP3).

## Quick Start (Desktop GUI)

Double-click **`MeetingSilenceTool.exe`** in the project folder. The default language is **English** and the default theme is **Dark**; use the **Language** dropdown and **☀ Light / ☾ Dark** button in the header to switch live between **English**, **فارسی (Persian)**, **العربية (Arabic)**, and dark/light themes:

1. Click **Choose folder…** and pick your recordings folder (or drag and drop a folder into the window). Scannable audio/video files in that folder (recursively) appear in the **Files to scan** tab with checkboxes (all checked by default). **Include shortcuts (.lnk)** is checked by default so Windows shortcuts to media files or folders are followed automatically (cycle-safe, duplicates ignored); uncheck it to scan only real files inside the folder. Uncheck any files you want to skip, or use **Select all** / **Select none**.
2. Set **Minimum silence** (default: 5 minutes).
3. Click **Start scan**. Only checked files are analyzed. Progress is shown in the same window; if you click **Stop**, completed files remain cached and the next run resumes from there.
4. In the **Results** tab, files with long silence and their gaps (start, end, length, cut range, peak level) are displayed. Each gap has a **▶ Play** button that opens the file at that exact start time in VLC (with seek bar, time display, and scrubbing; see **Troubleshooting**). All outputs are saved automatically in `reports/`: `report.html`, `silence_summary.csv`, `silence_intervals.csv`, and `report.json`. Use **Full report (HTML)** and **Reports folder** to open them.
5. **Remove selected gaps from one or more files (video or audio such as MP4/MP3):** click a file in the Results table to open its gaps below, check only the gaps you want to remove in the **Select** column, optionally click **Edit range** (or double-click a row) to manually shorten or lengthen a gap's cut start/end (with `-60s/-10s/+10s/+60s` buttons and **Reset to detected**), leave **Keep - old backup** checked (default) or uncheck it to delete the backup right after verification, click **Remove selected gaps**, and confirm. You can then immediately select other files and click **Remove selected gaps** to queue them too — up to **2 jobs** run concurrently (at most **1 video** at a time to protect disk throughput and temp space; audio+audio or video+audio run in parallel), and additional files wait in the queue automatically. Each original file is kept untouched in the same format with ` - old` appended to its name in the same folder (or ` - old2`, ` - old3`, … before the extension if already taken) — or deleted automatically after verification when **Keep - old backup** is unchecked — the new file keeps the **original name**, and its `title` metadata is set to the filename stem (original `artist`/contributors and other metadata are preserved). Afterwards, each updated file is re-analyzed and the report is rebuilt sequentially. Protected or too-short gaps cannot be checked.
6. **Selected folder only** limits results to the chosen folder; check **Show files without silence too** to include files without long silence.

The desktop GUI handles scanning, reporting, playback, and removing selected gaps from one file. Batch/automatic cutting of all files or exporting to another folder is done from the command line (see **Step 3**).

## Project Documentation

This README is the user and operations guide. The full documentation map is in [`docs/index.md`](docs/index.md):
[`docs/product.md`](docs/product.md) (goals, rules, and limits) · [`docs/architecture.md`](docs/architecture.md) (components, data flow, and error behavior) · [`docs/decisions.md`](docs/decisions.md) (durable decisions and rationale) · [`AGENTS.md`](AGENTS.md) (guidelines for coding agents).

## Method Summary

- **Speech detection:** Local `Silero VAD` ONNX model (CPU, no internet required). Only no-speech sections of **300 seconds or longer** (default) are reported/cut.
- **Resource management:** Scan worker count is automatic by default: one per **physical** CPU core (not logical/SMT threads), capped by available RAM (with a reserve for the OS and foreground apps) and pending file count. Workers run at `Below Normal` priority to keep the system responsive, larger files start first, and the chosen plan is printed in the `Resources:` line. VAD stays on CPU because the model is small and 32 ms stateful windows are slower on GPU; the GPU is used for `exact` video encoding (`h264_nvenc`).
- **Video cutting (default `smart` mode):** Lossless stream copy of video and audio without re-encoding; cut boundaries are aligned to video keyframes (typically every 4 seconds in Meet recordings) so a few extra seconds of silence may remain next to speech, but **no speech is ever lost**. This is much faster than re-encoding.
- **Exact cutting (`exact` mode):** Re-encodes video with `h264_nvenc` on a compatible GPU (or `libx264` if unavailable) for exact cut points; high quality (`CQ/CRF=21`) but much slower than `smart`. If stream copy is unavailable or fails verification, `smart` automatically falls back to `exact` for that file.
- **Audio:** MP3/AAC/MKV and other common formats are supported. In default `smart` mode, MP3 uses lossless direct `concat` stream copy (`-c:a copy`, accurate to ~24–26 ms frames, smaller output, no generation loss, automatic fallback to `exact`). Non-MP3 audio and `exact` mode re-encode (MP3 via LAME, AAC to `.m4a`), matching the nearest standard bitrate (up to `192k`) instead of inflating low-bitrate speech files. Selective gap removal works for audio files just like video.
- **Selective gap removal:** In the GUI (**Select** column) or via `cut-gaps`, only chosen gaps are removed from one file. The previous version stays untouched in the same format as `<stem> - old.<ext>` (` - old2`, …) in the same folder, the new file keeps the original name, and `title` is set to the file stem (preserving original `artist`/contributors and other metadata).
- **Safety & concurrency:** Outputs are always written to a temporary file first, verified with `ffprobe` (size, streams, duration), and moved into place only after verification. In `in-place` mode the original is removed/replaced only on full success; in `cut-gaps` the original is renamed to `<stem> - old.<ext>` first and restored if moving the new file into place fails. OS-backed locks under `reports/.locks/` and atomic report/CSV/HTML writes keep concurrent GUI, CLI, and MCP sessions from corrupting shared state or cutting the same file simultaneously, and the GUI auto-reloads external `report.json` updates every 2 seconds.

## Requirements

| Component | Role |
|---|---|
| Python 3.10+ with `numpy`, `onnxruntime`, `PyQt5` (GUI), and `mcp` (MCP server) | Silero VAD on CPU, desktop GUI, and AI-agent MCP stdio server |
| `ffmpeg` and `ffprobe` (in `PATH` or `FFMPEG`/`FFPROBE` env vars) | Media probing, audio extraction, and cutting |
| NVENC-capable GPU (optional) | Only for `exact` mode / fallback; otherwise `libx264` is used |
| `silero_vad.onnx` (included in the tool folder) | Local Silero VAD model (MIT license); offline |
| Free disk space on the target drive | Cutting needs temporary space close to the output file size (see **Cutting Notes**) |
| Windows + .NET Framework (for `MeetingSilenceTool.exe` only) | Native GUI launcher; normally preinstalled on Windows |

`silero_vad.onnx` is distributed under the MIT License; see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

## Command-Line Usage

For daily use the Quick Start GUI is enough. Use the CLI for scanning multiple folders at once, batch cutting, or advanced options.

### Step 1: Scan and Build Reports

You can scan a folder from the GUI (it runs the same `scan` command). From the CLI, pass folders or files:

```powershell
cd "C:\path\to\meeting-silence-tool"
python silence_tool.py scan "D:\Meetings" "E:\More Meetings"
```

To always scan the same default paths, set the `MEETING_SILENCE_ROOTS` environment variable (paths separated by `;`) and run `python silence_tool.py scan` or `1_scan_all.bat`.

- Recursively discovers media files and analyzes them with automatic parallel workers (physical CPU cores, free RAM, pending files). If interrupted, re-running resumes from where it left off (results are cached in `reports\cache`).
- Reports are updated periodically during scanning and again at the end.
- Runtime depends on file count, duration, and hardware; scanning runs on CPU and can take several hours for very large collections. Override workers manually with `--workers N`.

Outputs in `reports\`:

| File | Description |
|---|---|
| `report.html` | Interactive report (default `en` LTR; supports `--lang fa` / `--lang ar` RTL): summary cards, search, status filters, and expandable gap tables |
| `silence_summary.csv` | One-row-per-file summary (UTF-8 with BOM for Excel) |
| `silence_intervals.csv` | All gaps ≥ minimum silence: start, end, length, audio level, cut range |
| `report.json` | Full structured report data |
| `logs\scan.log` | Scan log |
| `scan_errors.json` | Files that failed analysis, if any |

Scan a subset of files:

```powershell
python silence_tool.py scan "D:\Meetings\Course A"
python silence_tool.py scan "D:\Meetings\2025-07-03 - Session 03.mp4"
```

To scan an explicit list of files (such as those checked in the GUI), place one path per line in a UTF-8 text file and pass `--paths-file list.txt` to `scan`.

### Step 2: Review the Report

Open `reports\report.html` in a browser. Files with long silence are highlighted under **With long silence** and with a green badge (**N gap(s)**). Click any row to expand its gaps:

- **Start / End / Silence length** and **Cut range** (after keeping the 0.4 s speech margin).
- **Audio level**: Quiet (green), Low, or Loud ⚠ (red), displaying both average (`avg`) and peak (`pk`) dBFS. Brief clicks inside dead silence (`mean_db <= -50 dBFS`) are shown as Low rather than Loud ⚠; sustained non-speech audio (such as music) stays flagged Loud ⚠.

### Step 3: Preview and Cut

Always preview first (`2_cut_preview.bat` or):

```powershell
python silence_tool.py cut --dry-run
```

Dry-run modifies no files; it prints the file list, estimated duration/size, and free disk space checks, and writes `reports\cut_plan.csv`.

Choose one cutting mode:

**A) In-place replacement** — replaces originals after building and verifying each output:

```powershell
python silence_tool.py cut --in-place
```

Or double-click `3_cut_inplace.bat` (shows dry-run preview first, then prompts Y/N).

**B) Export to another folder** (e.g., an external drive):

```powershell
python silence_tool.py cut --out "G:\meetings-clean"
```

In `--out` mode, the original folder structure (drive letter + relative path) is preserved, and existing outputs are skipped unless `--overwrite` is passed.

Test on a small subset:

```powershell
python silence_tool.py cut --in-place --limit 2
python silence_tool.py cut --out "C:\test-out" --only "Session 03"
```

#### Cutting Notes

- **Default mode is `smart`** (lossless copy). Because cuts align to keyframes, a few extra seconds of silence (typically ≤ 4 s per boundary in Meet recordings) may be kept; this margin is printed to the console and can be derived from `planned_cut_seconds` vs `cut_seconds` in `reports\logs\cut_log.jsonl`.
- **Disk space and speed:** `smart` cuts directly with `concat` (`inpoint`/`outpoint`) without creating intermediate segment files, so the target drive only needs temporary space close to the output file size (silent static screen footage has a low bitrate, so output size can be near the source size). If there is not enough room, it falls back to `exact` for that file; if that also does not fit, the file is skipped with a clear error. In `exact` and audio modes, long silent gaps are never decoded (direct `-ss`/`-t` seek per kept segment). In `cut --workers 0` (auto), audio files run in parallel up to physical CPU cores, `exact` NVENC video runs up to 2 concurrent jobs, and `smart`/`x264` stay single-threaded — all capped by RAM and free disk space.
- **Quality:** `smart` copies video/audio packets untouched; `exact` re-encodes video with `h264_nvenc -preset p5 -tune hq -cq 21` (or `libx264 -preset veryfast -crf 21`) and audio with `AAC 160k`.
- **Speech margin:** `0.4` seconds kept on each side of speech (`--pad`).
- **Audio files:** In default `smart` mode, MP3 uses lossless frame-level stream copy (`-c:a copy`, falling back to `exact` on errors). In `exact` mode (or for AAC/other formats), MP3 uses `libmp3lame` and AAC outputs `.m4a`, choosing the nearest standard bitrate (up to `192k`) so e.g. `128k` sources are not inflated to `160k`. When the extension changes in-place (`.aac` → `.m4a`), the original is removed only after verification succeeds.
- **Report after in-place cut:** Cut files are removed from the report, their caches move to `reports\cache\cut_done`, history is appended to `reports\logs\cut_log.jsonl` (one JSON record per line), and the report is rebuilt.
- **Failed/incomplete cuts:** Temporary files are cleaned up on error and originals remain untouched.
- **Files with no speech:** Files where no speech is detected (`no_speech`) are never cut automatically (so an entire recording is not deleted by mistake) and are flagged in the report.

### Step 4: Remove Selected Gaps from One File (CLI)

This performs the same operation as **Remove selected gaps** in the GUI. First make sure the file has been scanned, and note the 1-based gap numbers from the report or GUI:

```powershell
# Remove only gaps 1 and 3 (preview with --dry-run first)
python silence_tool.py cut-gaps "D:\Meetings\Session 03.mp4" --gaps 1,3 --dry-run
python silence_tool.py cut-gaps "D:\Meetings\Session 03.mp4" --gaps 1,3

# Works on audio files such as MP3 too
python silence_tool.py cut-gaps "D:\Meetings\Voice 01.mp3" --gaps 2

# Manually shorten or lengthen gap 1's cut range (HH:MM:SS, MM:SS, or seconds)
python silence_tool.py cut-gaps "D:\Meetings\Session 03.mp4" --gaps 1,3 --ranges "1=01:50:00-02:09:00" --dry-run
```

- The current file is renamed untouched to `Session 03 - old.mp4` (or `Session 03 - old2.mp4`, `Session 03 - old3.mp4`, … if already present); the new file keeps `Session 03.mp4` and sets `title` to `Session 03` (the filename stem), preserving the original `artist`/contributors and other metadata. ` - old` backups keep the original extension so they remain playable directly, and directory scans ignore them.
- Only the selected gaps are removed. Video and MP3 follow `--mode` (default `smart` lossless copy with automatic fallback to `exact`); other audio formats (M4A/AAC/…) always re-encode accurately.
- Afterwards, the new file is re-analyzed and the report is rebuilt (may take a few minutes for large files). Pass `--no-rescan` to skip re-analysis.
- If the container extension must change (`.aac` → `.m4a` or `.mov`/`.webm` → `.mp4`), the stem is kept and the original moves to `<stem> - old.<old ext>` (keeping its original extension).
- Gap numbers are evaluated against the current settings (`--min-silence`, `--pad`, `--max-gap-peak-db`); pass the same values as the report to match. Optional `--ranges "1=START-END,..."` overrides specific selected gaps (allowing shortening, lengthening, or cutting a formerly protected/too-short gap within `0..duration` and minimum `0.2 s`). Invalid numbers/ranges, unedited protected/too-short gaps, missing cache, or stale cache (modified file) exit with an error without touching the file. `--mode`, `--encoder`, and `--quality` work the same as in `cut`.

## Useful Options

| Option | Description | Default |
|---|---|---|
| `--min-silence 5m` | Minimum no-speech length to report/cut (seconds or `5m`, `30m`, `300`) | `300` s (5 min) |
| `--pad 0.4` | Seconds of audio kept around speech | `0.4` |
| `--max-gap-peak-db -20` | Do not cut gaps whose peak audio exceeds this level (dBFS) | off |
| `--mode smart` | `smart` (lossless keyframe-aligned copy) or `exact` (re-encode) | `smart` |
| `--encoder auto` | `auto` / `nvenc` / `x264` (for `exact` mode or fallback) | `auto` |
| `--quality 21` | Video quality in `exact` mode (lower = better) | `21` |
| `--only "Session 03"` | Only files whose path contains this text (repeatable) | all |
| `--limit 2` | Process at most N files | all |
| `--overwrite` | Overwrite existing outputs in `--out` mode | off |
| `--set-title` | (`cut` only) Set output `title` metadata to the filename stem (preserving `artist`/other tags) | off |
| `--gaps 1,3` | (`cut-gaps` only) 1-based gap numbers to remove from the file | required |
| `--ranges "1=01:50:00-02:09:00"` | (`cut-gaps` only) Optional manual start/end overrides for selected gaps (`HH:MM:SS`, `MM:SS`, or seconds) | off |
| `--dry-run` | (`cut` and `cut-gaps`) Preview plan/durations/backup without modifying files | off |
| `--no-rescan` | (`cut-gaps` only) Skip re-analyzing the new file after cutting | off |
| `--no-report` | (`cut-gaps` only) Skip rebuilding reports after cutting (used by the GUI queue) | off |
| `--delete-old` | (`cut-gaps` only) Delete the `<stem> - old.<ext>` backup immediately after the new file is verified and installed | off |
| `--prune-missing` | (`report` only) Move cache entries for files that no longer exist on disk into `reports/cache/cut_done` before rebuilding | off |
| `--lang en` | HTML report language: `en` (default), `fa` (Persian), or `ar` (Arabic) | `en` |
| `--workers 0` | Parallel workers for `scan` and `cut`; `0` = auto (`scan`: physical cores capped by RAM; `cut`: audio up to physical cores, `exact` NVENC up to 2, `smart`/`x264` 1) | `0` (auto) |
| `--force` | (`scan` only) Ignore cached results and re-analyze | off |
| `--no-shortcuts` | (`scan` only) Do not follow Windows `.lnk` shortcuts to files or folders | off (follows shortcuts by default) |

Rebuild the report with different settings (no rescan needed):

```powershell
python silence_tool.py report --min-silence 15m
python silence_tool.py report --min-silence 10m --max-gap-peak-db -20 --lang fa
```

## MCP Server (AI Agents)

`mcp_server.py` provides a stdio MCP server (powered by the installed `mcp` SDK) so AI agents (Claude Desktop, Cursor, Antigravity, Codex, etc.) can scan, inspect, preview, and cut silence safely without touching CLI flags manually. It wraps `silence_tool.py` in isolated subprocesses (no stdout interference, zero duplicated VAD/cut logic).

Example stdio MCP configuration (replace with your local path):

```json
{
  "mcpServers": {
    "meeting-silence-tool": {
      "command": "python",
      "args": ["C:\\path\\to\\meeting-silence-tool\\mcp_server.py"]
    }
  }
}
```

Available tools:

| Tool | Purpose |
|---|---|
| `get_status` | Environment check (`ffmpeg`, `ffprobe`, VAD model, optional `check_nvenc`), CPU/RAM, defaults, and report summary |
| `discover_media` | List scannable files in given paths (or `MEETING_SILENCE_ROOTS`) and whether each is cached |
| `scan_media` | Run Silero VAD scan, update cache, and rebuild reports (`min_silence="5m"`, `workers=0` auto, `lang="en"`) |
| `rebuild_report` | Rebuild HTML/JSON/CSV reports from existing cache without rescanning |
| `list_results` | Filter and paginate `reports/report.json` (`folder`, `status`, `search`, `include_gaps`) |
| `get_file_gaps` | Inspect one file's cache freshness, media specs, and 1-based gap indices |
| `preview_cut` | Safe dry-run preview of batch cutting (`reports/cut_plan.csv`) |
| `cut_silence` | Batch cut with safety gate (`confirm=False` runs a dry-run preview; pass `confirm=True` to execute) |
| `cut_gaps` | Single-file selective gap removal (with optional `ranges` overrides) keeping `<stem> - old.<ext>` backup and setting `title` while preserving `artist`/contributors (`dry_run=True` by default) |
| `get_logs` | Read recent `cut_log.jsonl` records, `cut_run.log`/`scan.log` lines, or `scan_errors.json` |

## Project Layout

```
meeting-silence-tool\
├─ MeetingSilenceTool.exe   Desktop GUI launcher (double-click)
├─ app.ico                  Application icon
├─ silence_tool.py          CLI entry point (scan / report / cut / cut-gaps)
├─ mcp_server.py            MCP stdio server exposing 10 typed tools to AI agents
├─ st_i18n.py               Lightweight i18n (en default / fa / ar) and RTL/LTR helpers
├─ st_core.py               Silero VAD analysis, cache, plan calculation
├─ st_report.py             HTML / CSV / JSON report generation
├─ st_cut.py                smart (direct concat copy) and exact (NVENC/x264) cutting + ` - old` backup
├─ silero_vad.onnx          Local Silero VAD model
├─ gui\
│  ├─ app.py                PyQt5 GUI (scan, results, playback, selective gap removal)
│  └─ launcher.cs           C# launcher source for MeetingSilenceTool.exe
├─ tests\
│  └─ test_smoke.py         Lightweight stdlib unittest smoke tests (temp dirs only)
├─ 1_scan_all.bat           Scan given paths or MEETING_SILENCE_ROOTS
├─ 2_cut_preview.bat        Cut dry-run preview
├─ 3_cut_inplace.bat        In-place cut with confirmation
├─ AGENTS.md                Guidelines for coding agents
├─ THIRD_PARTY_NOTICES.md   Silero VAD license (MIT)
├─ docs\                    Project documentation (index / product / architecture / decisions)
├─ reports\                 Reports, analysis cache, logs (gitignored)
└─ output\                  Default output folder for --out (gitignored)
```

Technical details of components, data flow, and error behavior are in [`docs/architecture.md`](docs/architecture.md).

Run the smoke tests from the repo root (uses temporary directories only):

```powershell
python -m unittest discover -s tests -v
```

## Test Results (Historical Evidence)

- **Real recordings:** Multiple real MP4/MP3/AAC files were scanned with default settings. A long Meet video was cut with both `smart` and `exact` (NVENC); A/V sync at splice points measured ~0.99–1.00 normalized correlation with clean decoding. `smart` was much faster than `exact` and kept output size close to the source (static silence has a low bitrate).
- **Synthetic audio files:** MP3 and AAC files with 11 minutes of silence were scanned and cut accurately, including in-place AAC → M4A conversion.
- **`exact` with `libx264`:** Verified on a synthetic video.
- **Unicode paths & B-frames:** `smart` cutting was tested on a Persian path containing spaces and an apostrophe with B-frames (`bf=2`).
- **Cut speed benchmarks (synthetic files):** On a 1080p24 video (316 MB, 240 s, 75% silence across 4 kept segments), direct `-ss`/`-t` seek-in decoding in `exact` with NVENC (`p5 -tune hq`) dropped runtime from `20.66s` to `9.34s` (**2.21× faster**, `max|AV|=33.3ms`, zero decode errors) and in `x264 veryfast` from `24.91s` to `20.12s`. In `smart` mode, direct `concat` with `inpoint`/`outpoint` dropped runtime on 316 MB from `2.04s` to `0.71s` and eliminated intermediate segment space. Lazy `nvenc_available()` probing saves `1.59s` per `smart` run. Across 4 concurrent `exact` NVENC jobs, 2 workers gave the best balance (`19.64s` vs `28.94s` sequential). In `run_cut_command` on 4 ten-minute MP3s (66% silence), auto 4-worker execution finished in `5.89s` vs `24.04s` sequential (**4.08× faster**).
- **Scan resource management:** On 12 synthetic 10-minute files (120 minutes total), auto-sizing selected 4 workers (~17 s, ~430× real-time, ~374 MB peak RSS tree); 5, 6, and 8 workers were all slower and used more memory (6 workers: ~23 s, ~100% CPU). Each worker used ~80–100 MB (plus ffmpeg).
- **Gap playback:** VLC detection across unusual install locations (registry and fixed-drive roots) and `--start-time` launch were verified on an 8-second synthetic video (`--start-time=6.500` ended ~6.5 s early). VLC stub, real `ffplay`, and OS default mock paths were tested; offscreen GUI checks confirmed per-row start times, missing-file warnings, and fallback messages.
- **Selective gap removal:** CLI tests verified single-gap removal in `exact` (24 → 18.8 s) and `smart` (keyframe-aligned, 20.02 s), automatic fallback to `exact` on a single-keyframe video, multi-gap removal (`--gaps 1,3` → 20.6 s), MP3 (20 → 15.8 s with `title`/`artist`), AAC → M4A keeping `.aac.old`, Persian filenames, and existing `.old` → `.old2` without overwriting; every `.old` backup matched the original byte-for-byte. `--dry-run`, missing cache, out-of-range index, and stale cache exited without touching the file. Offscreen GUI tests verified checkboxes, button enable/disable, confirm/cancel, missing-file warning, `.old` creation, duration and `title`/`artist` tags, and report rebuild.
- **Localization (`en`/`fa`/`ar`):** All 183 keys and format placeholders matched across `en`, `fa`, and `ar`; HTML reports and `report.json` were verified for all three languages (`ltr`/`rtl`); offscreen GUI tests confirmed `en` default (`LTR`), live switching `en → fa → ar → en`, and `LTR` preserved on path and log widgets.

## Troubleshooting

- **ffmpeg not found:** The tool checks `FFMPEG`/`FFPROBE` env vars, then `PATH`, then common install folders. Install `ffmpeg`/`ffprobe` and add them to `PATH` or set those environment variables.
- **Low disk space:** Always run `cut --dry-run` first. If the target drive does not have enough free space, `smart` falls back to `exact`; if that still does not fit, the file is skipped.
- **Interrupted scan:** Just re-run `scan`; cached files are skipped automatically.
- **System feels slow while scanning:** Worker count is chosen automatically and explained in the `Resources:` line (and in the GUI **Run log** tab). For even lighter load, pass `--workers 2` (or lower) from the CLI.
- **Playing from gap start:** The **▶ Play** button opens the file at the gap's `start` timestamp. Player resolution order: 1) **VLC** (preferred — seek bar, time display, scrubbing) with `--start-time=<seconds>` (plus item-scoped `:demux=avformat` for `.mp3` files to avoid VLC's `es` demuxer mis-seeking when the header frame bitrate differs from the audio stream), found via `VLC_PATH`/`MEETING_SILENCE_VLC`, `PATH`, Windows registry (`VideoLAN\VLC` and `App Paths\vlc.exe`), common install dirs, and `VLC` folders on fixed-drive roots (e.g., `X:\VLC`); 2) **OS default player** from the beginning (the status bar shows the timestamp to jump to); 3) **`ffplay`** (`FFPLAY`, `PATH`, or next to the resolved `ffmpeg`) with `-ss` before `-i` (exact start, keyboard seeking only). Set `VLC_PATH` if VLC is still not detected.
- **Remove selected gaps is disabled or fails:** The button stays disabled until at least one gap is checked; protected or too-short gaps cannot be checked. If you see "File not found", "Invalid gap", or stale-cache errors, the file was moved or modified after scanning — rescan first. Check **Run log** for details. After a successful cut, the edited file stays selected; if it no longer has long silence, **Show files without silence too** turns on automatically so it does not disappear from the table.
- **` - old` backups and metadata:** By default, previous versions remain in the same folder with ` - old` appended before the extension (`<stem> - old.<ext>`, `<stem> - old2.<ext>`, …) and are never overwritten. Uncheck **Keep - old backup** in the GUI (remembered across runs) or pass `--delete-old` to `cut-gaps` (or `delete_old=True` in MCP `cut_gaps`) to delete the backup automatically right after the new file is verified and installed. Because kept backups preserve the original format, you can play them directly in Windows by double-clicking; directory scans ignore them automatically (matching ` - old` / ` - old2`, … at the end of the stem). The new file keeps the original name with `title` set to the filename stem and preserves the original `artist`/contributors and other metadata.
- **Stale report:** Reports are always built from all caches in `reports\cache`; after an in-place cut, caches of cut files move to `reports\cache\cut_done`.
- **GUI will not launch:** `MeetingSilenceTool.exe` launches `gui\app.py` via `pythonw.exe` and PyQt5. If Python moved, set `MEETING_SILENCE_PYTHONW` to the new `pythonw.exe` path (rebuild instructions are in `docs/architecture.md`).
- **Some files missing in the GUI:** Check the **Selected folder only** and **Show files without silence too** checkboxes. The full list is always in `reports\report.html` and the CSV files.

## Companion 4-Repo Media Suite

`meeting-silence-tool` works seamlessly with three companion MCP-enabled repositories:
1. **`meeting-silence-tool`** (this repo) — detects and cuts long no-speech gaps first (and automatically skips `_backup_originals`, `_test_comparison`, and `_profile_samples` directories).
2. **`compression-calculator`** — estimates post-cut sizes with calibrated `P10–P90` bands.
3. **`media-archive-compressor`** — compresses video and audio archives (and automatically ignores `<stem> - old.<ext>` / `- old2` backups created here).
4. **`thermal-guard`** — monitors CPU/GPU/SSD/battery health and guards `ffmpeg.exe` across both `meeting-silence-tool` and `media-archive-compressor`.

## License

This project is licensed under the [MIT License](LICENSE). The bundled `silero_vad.onnx` model remains under its MIT License; see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
