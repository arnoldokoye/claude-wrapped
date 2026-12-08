---
name: wrapped
description: Make a cinematic, tap-through "year wrapped" story of the user's own Claude Code setup from its local logs (sessions, peak hour, most-typed words, memories, tools, models, coworker agents), plus an optional smooth 1080x1920 MP4 for posting. Use for /wrapped, "Claude wrapped", or "a year in review of my setup".
---

# Wrapped

Turns the user's local Claude Code history into a 14-scene story page, told by the assistant to its owner.
Everything runs locally and read-only. Nothing is uploaded unless the user publishes the result.

## Steps

1. **Count.** Run from this skill's folder:
   `python3 scripts/wrapped_stats.py --out <work>/stats.json`
   Add `--index-db <path>` only if the user keeps a SQLite conversation index. It takes 1 to 3 minutes.
   It reads `~/.claude/projects/**/*.jsonl`, memory files, skills, agents, hooks and the config git log, plus
   `~/.codex` and `~/.gemini` if present. It never writes outside `--out`.
2. **Review for privacy and write `<work>/public.json`.** Read `stats.json`, then write overrides. Only fields the
   build script allows reach the page. Fill in:
   - `short_prompts`: keep plain phrases ("continue", "yes please"). Drop single letters, menu picks, names
     and anything that reveals a project or a person.
   - `top_projects`: `[]` unless the user approves each name. The skills scene replaces it.
   - `top_tools`: rename to plain English (Bash → Commands, WebFetch → Web pages read, Read → Files read).
   - `top_skills`: readable names. Drop private skill names if the user wants.
   - `by_month`: only months with data, as `{"month": "YYYY-MM", "value": <prompts>}`.
     Set `copy.vol_unit` to `"prompts"`.
   - `models`: `claude-*` ids with more than 20 messages.
   - `coworkers`: `{"codex": {"sessions", "first"}, "gemini": {"sessions", "first", "unit"}}` from the stats.
   - `memory.by_type`: drop `unknown`.
   - `archetype`: `{"name": "The <two-word type>", "line": "<one sentence citing two real numbers>"}`.
     Pick it from the strongest traits, such as night-owl share, subagent runs, plan-first skills or corrections.
   - `copy`: optional lines per scene. Keys: `intro_kicker intro_title intro_line met_line vol_line clock_line
     words_line stop_line compact_line mem_line tools_line cw_line models_line cfg_line skills_title
     skills_line outro`. Every number in a line must match `stats.json`.
   - `share_url`: optional link for the "Make your own" button.

   Transcripts older than Claude Code's `cleanupPeriodDays` (default 30) are gone. When the first month with data
   is late in the year, say "since <month>, when my records start" in `vol_line` and `met_line`.
3. **Build.** `python3 scripts/build_wrapped.py <work>/stats.json <work>/public.json <work>/index.html`
   Then grep `index.html` for the home folder name, project names and `@`. Expect zero hits.
4. **Look.** `scripts/shoot.sh <work>/index.html <work>/shots 720,1280` renders every scene, using Chrome headless
   (set `CHROME` on Linux), and writes `shots/sheet.png`. Read the sheet. Fix any clipped text or empty scene, then
   rebuild.
5. **Video (optional).** This needs Python Playwright with Chromium, and ffmpeg.
   `python3 scripts/record.py <work>/index.html <work>/wrapped.mp4 [ffmpeg-path]`
   The page's `#frames` mode pauses its clock and steps it one frame at a time, so the MP4 is smooth at 30 fps
   on any machine. It takes about 5 minutes for 60 seconds of video.
6. **Deliver.** Open `index.html` and the MP4. Offer to publish the page (it is one self-contained HTML file).
   Posting is the user's call.

## Page modes

- `index.html`: interactive. Tap the right side to advance, the left side to go back, hold to pause, or use
  arrow keys and space. The memory scene's legend filters the dots.
- `#scene-N`: a still of scene N with animations finished (used by `shoot.sh`).
- `#frames`: stepped clock for `record.py`.

## Tests

`cd tests && python3 -m unittest test_wrapped_stats`
