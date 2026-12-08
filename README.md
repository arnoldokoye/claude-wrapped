# Claude Wrapped

A year-in-review story for your own Claude Code setup, told by the assistant to you.
It is 14 tap-through scenes: the day you met, your sessions by month, your peak hour, the words you type most,
how many times you stopped it mid-sentence, a spiral of every memory it keeps, the tools it ran,
its coworker agents (Codex, Gemini), the models it ran on, and your builder type.
It can also render a smooth 1080x1920 MP4 for posting.

Everything is computed locally from `~/.claude`, read-only. Nothing leaves your machine unless you post it.

## Install

```bash
git clone https://github.com/arnoldokoye/claude-wrapped && cp -R claude-wrapped/skills/wrapped ~/.claude/skills/
```

Then in Claude Code, type `/wrapped`. Claude counts your stats, keeps private details off the page,
writes the captions, builds `index.html`, checks every scene, and opens it.

## Run it by hand

```bash
cd ~/.claude/skills/wrapped
python3 scripts/wrapped_stats.py --out ~/wrapped/stats.json
# write ~/wrapped/public.json (see SKILL.md for the fields), or use {} for defaults
python3 scripts/build_wrapped.py ~/wrapped/stats.json ~/wrapped/public.json ~/wrapped/index.html
open ~/wrapped/index.html
```

Video, optional (needs `pip install playwright && playwright install chromium`, and ffmpeg):

```bash
python3 scripts/record.py ~/wrapped/index.html ~/wrapped/wrapped.mp4
```

## Privacy

`stats.json` can hold project folder names and short phrases you typed. Only fields that
`build_wrapped.py` allows reach the page, and project names are left out unless you add them.
Read your page before you share it.

## Notes

- Claude Code deletes old transcripts after `cleanupPeriodDays` (default 30). Your story starts where your logs do.
- Python 3.9+ standard library only for the stats. The page loads two Google Fonts.
- Tests: `cd skills/wrapped/tests && python3 -m unittest test_wrapped_stats`

MIT licensed.
