# Mini Cities — Gemini Agent Rules

> Supplements `AGENTS.md` inside the `Tiny World/` project folder.

## Crash Recovery & Context Hygiene

### 1. Live Checkpoint File (`docs/STATUS.md`)
- Git-tracked "Resume Here" file, kept **strictly under 120 lines** (overwrite stale details rather than appending endlessly).
- Update `docs/STATUS.md` **before** starting any Priority item, **immediately after** long-running renders, tile bakes, or GIS exports (logging exact paths, counts/dimensions, and timestamps), and **immediately** on any blocker, pause, or completion.

### 2. Incremental Roadmap & Micro-Checkpoints
- **Roadmap (`docs/ROADMAP.md`):** Check off `[x]` on individual sub-items (`1A`, `4A`, `2C`) as each is verified, keeping IDs consistent across `ROADMAP.md`, `STATUS.md`, and commit messages.
- **Git Commits:** Commit at the end of every verified sub-item or self-contained vertical slice rather than letting multi-step edits sit uncommitted. Keep `.gemini/` scratch notes gitignored.

### 3. Gitignored Asset Ledger
- Maintain a compact table in `docs/STATUS.md` tracking heavy gitignored outputs (`output/tiles/`, `data/processed/*.gpkg`) with file paths, timestamps, and the commit hash they were built from so new sessions know whether local assets match `HEAD`.

### 4. Context & Tool Guardrails (Prevent `agentexecutor` Crashes)
- **Never dump large payloads:** Read large files using specific line ranges; redirect verbose CLI/build logs to `.gemini/last_run.log` and inspect only the tail/errors.
- **Image inspection cap:** Inspect no more than 1–2 preview images per turn; never load full-resolution tile sheets directly into chat.
- **Proactive thread rotation:** After 2–3 heavy render/verify cycles or ~15 tool calls, update `docs/STATUS.md` and prompt the user to start a fresh thread before context degrades.

### 5. Crash-Recovery Startup Procedure
Every new or recovered session must execute these steps before editing code or running pipeline commands:
1. Read `docs/STATUS.md` and run `git status` + `git log -n 5 --oneline`.
2. If `git status` shows uncommitted changes from a prior crash, run `git diff` (and a quick syntax/build check) to verify whether partial edits are safe to keep or need rollback.
3. Output a concise 3-part brief: **Safe on Disk / Git**, **Where We Stopped**, and **Exact Next Step**, then wait for confirmation or proceed with the single next sub-item.
