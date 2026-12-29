# Documentation Index

Audience: users, maintainers, and coding agents. This index lists every project document (inside and outside `docs/`) with its scope, audience, and status. All sources below are **current**; there are no separate roadmaps or archived design docs.

| Document | Covers | Audience / When to read |
|---|---|---|
| [README](../README.md) | User & operations guide: GUI quick start (`MeetingSilenceTool.exe`), requirements, `scan`/`report`/`cut`/`cut-gaps` commands, options, disk space, troubleshooting, and historical test results | Users and operators; for running and debugging |
| [AGENTS.md](../AGENTS.md) | Pre-work checklist, doc update rules, and minimal-coding guidelines for coding agents | Agents; before any change |
| [product.md](product.md) | Goal, users, capabilities (including the desktop GUI and languages), core workflows, observable rules, and limits | Users and contributors; when evaluating or changing behavior |
| [architecture.md](architecture.md) | Components (CLI, i18n, GUI, launcher), responsibilities, data flow, persisted state, dependencies, boundaries, and error behavior | Contributors and agents; before modifying code |
| [decisions.md](decisions.md) | Durable decisions and rationale (`D1`–`D8`): default `smart` cutting, VAD settings, thin GUI over CLI, scan resource management, selective gap removal with ` - old` backup and `title` metadata (preserving `artist`/contributors), cut speed optimizations, lightweight i18n, and queued GUI gap removal | Maintainers; before high-risk changes |
| [LICENSE](../LICENSE) | MIT License for this repository (bundled `silero_vad.onnx` stays under its MIT License in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)) | Users and contributors; licensing and redistribution |

Notes:
- `reports/` and `output/` are runtime outputs, not project documentation; they are gitignored and never committed to this public repository.
- There is no database; `docs/database.md` is not needed (see [architecture.md](architecture.md)).
- Separate per-module docs and future roadmaps are intentionally omitted; technical details live in [architecture.md](architecture.md) and the code.
