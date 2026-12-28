# Coding Agent Guidelines

This project keeps its documentation map in [docs/index.md](docs/index.md), listing every source (including [README](README.md) and this file) with audience and status.

## Before You Start
- Read `docs/index.md` and the sources relevant to your task, and verify actual behavior in the code.

## After a Meaningful Change
Assess impact on documentation and update only affected sources with minimal edits:
- Product behavior, rules, or limits → `docs/product.md`
- Technical structure, data flow, boundaries, or error behavior → `docs/architecture.md`
- Durable decisions and rationale → `docs/decisions.md`
- Installation, commands, options, troubleshooting → `README.md`
- Adding, changing, removing, or re-scoping a doc → `docs/index.md`

If a change has no semantic impact, no doc update is needed; note why in your report. Keep current state, decisions, plans, and historical evidence separate. Documentation is written in English; keep filenames, code identifiers, and paths exact.

## Tool-Specific Notes
- Keep docs lightweight; modules are small and separate per-module docs are unnecessary.
- Before finishing code changes: `python -m py_compile st_i18n.py st_core.py st_report.py st_cut.py silence_tool.py mcp_server.py gui\app.py tests\test_smoke.py`, `python -m unittest discover -s tests -v`, plus `python silence_tool.py report` and `python silence_tool.py cut --dry-run`.
- The GUI (`gui/app.py`) is a thin shell over the CLI: do not duplicate scan/cut logic in it, and keep it aligned with `silence_tool.py scan` and `reports/report.json`. For headless logic tests use `QT_QPA_PLATFORM=offscreen` (run scan tests on a temporary copy of the tool so real `reports/` is not polluted).
- After changing `gui/app.py`, `gui/launcher.cs`, or `app.ico`, rebuild `MeetingSilenceTool.exe` from the repo root: `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /target:winexe /codepage:65001 /win32icon:app.ico /out:MeetingSilenceTool.exe /r:System.Windows.Forms.dll gui\launcher.cs`.
- In `st_cut.py`, the offsets `ks + 0.001` (segment start) and `ke - 0.020` (segment end) are empirically tested; changing them without testing may add an extra GOP to `smart` output (rationale in `docs/decisions.md`).
- In `st_core.py`, do not speed up VAD windows with striding/skipping; prior testing caused missed speech. Changing `SR`, `WIN`, `CLOSE_GAP`, or `VAD_PAD` must bump `CACHE_VERSION`.
- Do not list `reports/` or `output/` as project documentation; they are runtime outputs and gitignored.
- This repository is public: never include personal paths, filenames, or details of personal media files in code, docs, tests, or commits. Use `MEETING_SILENCE_ROOTS` for default scan roots.

## Minimal Coding Principles (ponytail)
Default level is `full` (unless the user asks for `lite`, `ultra`, or to stop):
- Before editing, check the full blast radius (callers, tests, config, data/compatibility risk). Unrequested extra features are out of scope.
- Pick the smallest complete change: deleting beats adding; prefer existing repo code, then stdlib/platform, then installed dependencies, and add no new dependency for a few lines.
- Do not add speculative abstractions, wrappers, config knobs, boilerplate, or "for later" code. Preserve repo structure and write the shortest readable diff. Comments explain "why" only (one line).
- For bug fixes, find all callers first and fix the root cause once in shared code. Do not drop validation or error handling when moving or merging code.
- Non-trivial new logic (branches, loops, parsers, security, or new scripts) needs a small check/test. Mark shortcuts with known limits using `shortcut: <limit>, <when to upgrade>`.
- Never remove: trust-boundary validation, data-loss-preventing error handling, security, accessibility, hardware/empirical calibrations, or anything the user explicitly asked for.
- At the end of your response, state in 1–2 lines what was skipped or untested and any remaining risk.
