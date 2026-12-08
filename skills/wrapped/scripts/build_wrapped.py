#!/usr/bin/env python3
"""Build the Wrapped story page from stats.json plus a reviewed public.json.

usage: build_wrapped.py stats.json public.json out/index.html

Only whitelisted fields reach the page, so nothing from stats.json leaks unless it is listed here.
public.json overrides stats.json and carries the privacy-reviewed lists (projects, words) and the copy.
"""
import json, sys, pathlib

KEEP = {
    "year": None, "generated": None, "owner_label": None, "days_together": None, "peak_hour": None,
    "night_owl_share": None, "by_hour": None, "share_url": None, "copy": None, "archetype": None,
    "active_dates": None,
    "birth": ["date"],
    "totals": ["sessions", "subagent_sessions", "human_prompts", "tool_calls", "bash_commands",
               "files_edited_unique", "output_tokens", "interruptions", "compactions", "active_days",
               "longest_streak_days", "projects"],
    "memory": ["count", "by_type"],
    "config": ["skills", "agents", "hooks_registered", "commits", "first_commit"],
}
LISTS = {
    "by_month": ["month", "sessions", "value"],
    "top_skills": ["name", "count"],
    "short_prompts": ["text", "count"],
    "top_tools": ["name", "count"],
    "models": ["id", "first", "last", "messages"],
    "top_projects": ["name", "sessions"],
}


def pick(d, keys):
    return {k: d[k] for k in keys if k in d}


def build(stats, public):
    merged = {**stats, **public}
    out = {}
    for k, sub in KEEP.items():
        if k in merged:
            out[k] = merged[k] if sub is None else pick(merged[k] or {}, sub)
    for k, sub in LISTS.items():
        if k in merged:
            out[k] = [pick(x, sub) for x in merged[k] or []]
    cw = merged.get("coworkers") or {}
    out["coworkers"] = {
        "codex": pick(cw.get("codex") or {}, ["sessions", "first"]),
        "gemini": pick(cw.get("gemini") or {}, ["sessions", "first", "unit"]),
        "lanes_done": cw.get("lanes_done", 0),
    }
    if out.get("peak_hour") is None and out.get("by_hour"):
        h = out["by_hour"]
        out["peak_hour"] = h.index(max(h))
    return out


def main():
    stats = json.load(open(sys.argv[1]))
    public = json.load(open(sys.argv[2]))
    dest = pathlib.Path(sys.argv[3])
    tpl = (pathlib.Path(__file__).parent / "template.html").read_text()
    a, b = tpl.index("/*__DATA__*/"), tpl.index("/*__END__*/")
    data = json.dumps(build(stats, public), ensure_ascii=False).replace("</", "<\\/")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(tpl[:a] + "/*__DATA__*/" + data + tpl[b:])
    print(dest)


if __name__ == "__main__":
    main()
