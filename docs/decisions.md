# Durable Decisions

Status: current. Audience: maintainers and agents before high-risk changes. Only decisions whose rationale matters going forward are recorded here. If a decision is superseded, its entry is kept and linked to its replacement.

## D1 — Default to Lossless Keyframe-Aligned Video Copy (`smart`)

- **Status:** Accepted (active).
- **Context:** Multi-hour Meet recordings must be trimmed on a laptop with limited disk space. Full re-encoding slightly degrades quality and is far slower.
- **Decision:** Default `--mode smart`: direct stream copy aligned to safe keyframe boundaries for video (widening keep segments outward) and exact `keep_segments` frame boundaries for MP3 (no keyframe probe, `-map 0:a:0`, `-id3v2_version 3`). If keyframes are unsuitable, half or more of planned silence would remain, disk space is insufficient, or `concat`/verification fails, fall back automatically to `exact` for that file. Non-MP3 audio uses `exact`, and `_match_audio_bitrate_k` matches the nearest standard bitrate in `32..192k` so low-bitrate speech files are not inflated (e.g. `128k` stays `128k`).
- **Rationale & evidence:** On a long session recording, `smart` was >20× faster than NVENC `exact` with A/V sync correlation ~0.99–1.00 and clean decoding. Static silent screen footage has a low bitrate, so output size stays close to source size.
- **Consequences:** Boundaries keep up to ~1 GOP (~4 s in Meet) of extra silence so no speech is lost; duration-based size estimates do not apply; target drive needs temp space close to source size; `exact` remains for fallback and exact cuts. (Direct `concat inpoint/outpoint` implementation replacing temp `seg_*.mkv` files: see `D6`.)
- **Empirical offsets:** Start seeks **1 ms after** the keyframe (`ks + 0.001`) and segment ends **20 ms before** the next keyframe (`ke - 0.020`). Seeking 0.5 ms before the keyframe made ffmpeg snap back to the previous keyframe (in testing: ~4 s longer with 97 extra frames).

## D2 — Silero VAD with Full Window Hop

- **Status:** Accepted (active).
- **Context:** Silence must reflect actual absence of speech rather than loudness alone; background noise should not split speech, and striding must not miss words.
- **Decision:** Local Silero VAD ONNX on 512-sample windows at 16 kHz (full hop, no striding), 64-sample context, default threshold `0.5`. Windows below `-65 dBFS` skip inference and reset model state. Speech runs separated by `< 0.45 s` merge and receive `0.15 s` padding; only gaps `>= 300 s` (configurable; originally 600 s) are reported/cut.
- **Rationale & evidence:** Striding tests dropped noticeable speech segments, so full hop is mandatory. Skipping digital-silence windows (`< -65 dBFS`) speeds up long silences with zero model cost.
- **Consequences:** Runs on CPU (no GPU/internet). Changing `threshold` or `DEAD_DB` invalidates caches automatically; changing `SR`, `WIN`, `CLOSE_GAP`, or `VAD_PAD` must bump `CACHE_VERSION`.

## D3 — Thin Desktop GUI Over the CLI (PyQt5 + Native Launcher)

- **Status:** Accepted (active).
- **Context:** Everyday users want a double-clickable window to pick a folder, review silence timestamps, and remove chosen gaps without memorizing CLI commands. Detection, caching, and reporting already live in the CLI.
- **Decision:** `gui/app.py` is a thin PyQt5 front-end that invokes `silence_tool.py scan` and `silence_tool.py cut-gaps` via `QProcess` and displays `reports/report.json`. No VAD/report/cut logic is duplicated. `MeetingSilenceTool.exe` is a tiny C# launcher that finds `pythonw.exe` and runs `gui/app.py` without a console instead of bundling PyInstaller.
- **Rationale & evidence:** PyQt5 5.15 worked with no new dependencies; Windows `csc.exe` produces a tiny native launcher. End-to-end tests confirmed identical caching, reporting, and selective gap removal behavior to the CLI.
- **Consequences:** The exe is not standalone and requires local Python/PyQt5 (`MEETING_SILENCE_PYTHONW` if relocated). Batch cutting and advanced flags stay in the CLI. GUI changes should be verified offscreen and via `MeetingSilenceTool.exe`.

## D4 — Scan Resource Management: Physical Cores, RAM Budget, Low Priority, CPU VAD

- **Status:** Accepted (active).
- **Context:** Scanning 50–60 recordings must not freeze the desktop or exhaust RAM while still utilizing hardware efficiently.
- **Decision:** Auto worker count (`--workers 0`): one per **physical** core (not SMT/logical threads), capped by free RAM (`WORKER_MEM_MB = 300`, reserve `max(768 MB, 15% total RAM)`) and pending file count. Each worker runs a single-threaded ONNX session (`intra/inter_op = 1`) at `Below Normal` priority on Windows (`nice 5` on POSIX), inherited by its `ffmpeg` child. Largest files start first and ETA is byte-weighted. `--workers N` overrides manually up to pending count. The GUI omits `--workers` to stay automatic.
- **Rationale & evidence:** Silero VAD operates on tiny stateful 32 ms windows; CPU ONNX Runtime is faster than per-window GPU launch/copy overhead, and `ffmpeg` audio extraction is CPU-bound. Benchmarks showed throughput peaking at physical core count while extra SMT workers ran slower. Reusing a single 576-sample input buffer keeps output bit-identical while trimming loop CPU by ~3–7%.
- **Consequences:** Worker counts adapt dynamically and log in `Resources:`. Changing RAM constants requires re-benchmarking. macOS without `psutil` applies only the physical-core cap.

## D5 — Selective Gap Removal with ` - old` Backup, Original Name, and `title` Metadata

- **Status:** Accepted (active; backup naming updated to preserve the original extension, and `artist` is no longer overwritten).
- **Context:** Users need to delete only specific reported silence gaps from one video or audio file, keep an untouched copy that remains directly playable, preserve the original filename, and keep original contributor/artist tags intact without duplicating cutting logic in the GUI.
- **Decision:** `cut-gaps <path> --gaps <i,j>` reuses `build_plan`, `keep_segments`, and `cut_one` (video and MP3 default to `smart` stream copy with `exact` fallback; other audio uses `exact`). Optional `--ranges "1=START-END,..."` overrides individual selected gaps (including formerly protected/too-short ones) with bounds/length validation and overlap merging. After `verify_output`, the original is renamed via `os.replace` to `<stem> - old.<ext>` (or `<stem> - old2.<ext>`, ` - old3`, …) keeping its original extension, and the new file takes the original path with `-metadata title=<stem>` while preserving existing `artist`/contributors and other container metadata via `-map_metadata` (originally `artist=<stem>` was also set, which overwrote Windows Explorer's "Contributing artists" column). (Originally `<full filename>.old` was used so discovery ignored backups; updated so backups open directly in Windows while `discover` skips them via `is_old_backup` matching ` - old(?:[2-9]|[1-9]\d+)?$` on the stem during directory walks.) Old cache retires to `cut_done`, the new file is re-analyzed, reports rebuild, and `cut_log.jsonl` records `backup` and `metadata`.
- **Rationale & evidence:** Initial flow verified on synthetic MP4/MP3/AAC files covering single/multi-gap removal, `smart` fallback, container extension change, Persian names, backup numbering, error guards, and offscreen GUI flows. Updated `unique_old_path`, `is_old_backup`, and `artist`/contributor preservation are covered by `tests/test_smoke.py`.
- **Consequences:** ` - old` backups consume extra disk space until deleted manually, remain playable by double-clicking in Windows, and are skipped by directory scans unless passed explicitly as a single file. Re-analysis after cutting takes time on very large files.

## D6 — Measurement-Driven Cut Speed Optimizations

- **Status:** Accepted (active).
- **Context:** Cutting priority is maximum **safe** speed rather than blind resource saturation. On the reference laptop (4 physical / 8 logical cores, GTX 1650 4 GB, single shared NVMe SSD with limited free partition space), unrestricted parallelism can hurt throughput or exhaust disk space.
- **Decision:** Four minimal changes based on benchmarks: (1) in `exact` and audio cuts, when `len(segs) <= 24` and skipped silence `>= max(5.0, len(segs) * 4.0)` seconds, pass each kept segment via `-ss s -t d -i src` directly to `concat` (CPU decode, not `-hwaccel cuda`) so long silent gaps are never decoded; (2) in `smart`, replace intermediate `seg_*.mkv` extraction with direct `concat` demuxer `inpoint`/`outpoint` (preserving `ks + 0.001` / `ke - 0.020`, omitting `inpoint` at `ks <= 0.001` and `outpoint` at EOF); (3) resolve `nvenc_available()` lazily and cache it so `smart` runs skip the probe unless fallback occurs; (4) in `cut --workers 0`, parallelize single-threaded audio encoders up to `plan_workers` and `exact` NVENC up to 2 concurrent jobs (capped by RAM and free disk space), keeping `smart` and `x264` sequential.
- **Rationale & evidence:** On synthetic 1080p24 (316 MB, 240 s, 75% silence, 4 segments): `exact` NVENC `p5 -tune hq` improved `20.66s → 9.34s` (**2.21×**, `max|AV|=33.3ms`, clean decode) and `x264 veryfast` `24.91s → 20.12s`. CPU decode beat `-hwaccel cuda` on 720p (`3.32s` vs `4.02s`) and 20 segments (`5.19s` vs `6.52s`); for 20 tiny gaps `trim+concat` edged out seek (`4.86s` vs `5.19s`), motivating the threshold. Direct `concat` in `smart` improved unbiased 2-round runs from `0.40–0.43s` to `0.14–0.15s` (316 MB: `2.04s → 0.71s`), avoided an 8.7 s extra GOP on B-frame `.mkv`, and halved temp disk requirements. Lazy NVENC probing saves `1.59s` per `smart` run. Across 4 NVENC jobs: 1 worker `28.94s`, 2 workers `19.64s` (**1.47×**), 3 workers `20.36s` (contention). Across 4 ten-minute MP3s (66% silence) in `run_cut_command`: 1 worker `24.04s` vs auto 4 workers `5.89s` (**4.08×**).
- **Consequences:** `h264_nvenc` stays at `p5 -tune hq` (`p4` was only ~8% faster). `--workers N` is exposed on `cut` for manual throttling. `cut-gaps` automatically inherits optimizations (1)–(3). Parallel `smart` cutting may be revisited only on setups with multiple independent physical drives.

## D7 — Lightweight Multi-Language Support (`en` Default, `fa`, `ar`)

- **Status:** Accepted (active).
- **Context:** The application must support English (primary and default), Persian, and Arabic without introducing external translation dependencies or build steps.
- **Decision:** Keep all GUI and HTML report strings in one stdlib module (`st_i18n.py`) with matched keys for `en`, `fa`, and `ar`. Default is `en` (`LTR`); `fa` and `ar` render `RTL`. The GUI language selector switches layout direction and all visible text live, saves to `QSettings`, and passes `--lang` to `scan`/`report`/`cut-gaps`. Pre-Python launcher dialogs in `gui/launcher.cs` are English.
- **Rationale & evidence:** Avoids `gettext`/`.po` and Qt Linguist (`.ts`/`.qm`) toolchains. Automated checks confirmed all 183 keys and format placeholders match across `en`/`fa`/`ar`, HTML reports/`report.json` render cleanly in all three languages, and offscreen GUI switching (`en → fa → ar → en`) preserves `LTR` on path and log widgets.
- **Consequences:** Adding strings or languages requires editing only `st_i18n.py`; CLI console output and CSV headers remain English.

## D8 — Queued GUI Gap Removal with Bounded Concurrency and Serialized Report Rebuilds

- **Status:** Accepted (active).
- **Context:** Users want to queue multiple files from the GUI while earlier `cut-gaps` jobs are running, and overlap work where safe without corrupting shared report files or saturating disk I/O.
- **Decision:** Add `--no-report` to `cut-gaps` and run a FIFO scheduler in `gui/app.py` with `MAX_CONCURRENT_CUTS = 2` (capped by `physical_core_count()`) and `MAX_CONCURRENT_VIDEO_CUTS = 1`. Audio jobs may overlap with each other or with one video job (skipping blocked video items so audio jobs do not stall behind them). Duplicate jobs on the same file (active, queued, or awaiting report reload) are blocked. Report rebuilds run through a single serialized `QProcess` (`_report_proc` + `_report_dirty`) so `report.html`/`report.json`/CSVs never face concurrent writes.
- **Rationale & evidence:** Per `D6`, running two video copies simultaneously on a single NVMe SSD risks I/O contention and doubles temp space, whereas overlapping CPU re-analysis or audio cuts speeds up batches while leaving CPU headroom for the desktop. Per-file caches and temp filenames are already isolated by SHA1 key. Scheduler rules and `--no-report` are covered in `tests/test_smoke.py`.
- **Consequences:** `cut-gaps` CLI remains safe for standalone use (rebuilds reports by default); the GUI passes `--no-report` and owns report refresh. `scan` remains mutually exclusive with active/queued `cut-gaps` jobs.
