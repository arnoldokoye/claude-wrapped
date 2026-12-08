#!/usr/bin/env python3
"""Build a local Claude Code year in review using only the Python standard library."""

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile


TOTALS = (
    "sessions subagent_sessions human_prompts assistant_messages tool_calls "
    "bash_commands files_edited_unique files_read_unique output_tokens input_tokens "
    "cache_read_tokens interruptions compactions active_days longest_streak_days projects"
).split()
TOKEN_FIELDS = {
    "output_tokens": "output_tokens",
    "input_tokens": "input_tokens",
    "cache_read_tokens": "cache_read_input_tokens",
}
WRAPPER = re.compile(
    r"<\s*/?\s*(?:command-(?:name|message|args)|local-command-[\w-]+|"
    r"system-reminder|task-notification|user-prompt-submit-hook|"
    r"ide[_-][\w-]+|bash-(?:input|stdout|stderr)|tool_result)\b", re.I
)
INTERRUPTION = "[Request interrupted by user"
CONTINUATION = "this session is being continued"
CREDENTIAL = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:"
    r"(?:sk|pk|rk|gh[opusr]|github_pat|xox[baprs])[_-][A-Za-z0-9_-]{10,}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|eyJ[A-Za-z0-9_-]{10,}|AIza[A-Za-z0-9_-]{20,}|"
    r"ya29\.[A-Za-z0-9_-]{10,})"
)
SENSITIVE = re.compile(r"[@/\\~]|\d{4,}|\b[\w-]+\.[a-z][a-z0-9-]*\b|\b(?:https?|ftp|file|mailto):", re.I)
LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,79}\Z")
PROJECT_LABEL = re.compile(r"[A-Za-z0-9_ .+-]{1,80}\Z")
OPAQUE = re.compile(r"(?:[a-fA-F0-9]{16,}|[A-Za-z0-9]{24,})")
WORDS = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)
# A small vocabulary keeps the public phrase list free of names, identifiers and free-form values.
GENERIC_WORDS = frozenset("""
    a about actually add again all alright already also am an and another any are as ask at back
    be been best bit both build can change check clean close complete confirm consider continue
    correct could current delete did do does doing done dont down earlier easy either end enough
    exactly example explain far fast file files final find fine finish first fix follow for
    from further get give go going good got great had has have help here hey hi how i if improve
    in instead is it its just keep know last later left less let lets like little look looks
    make many me mean more most much my need new next nice no now of okay ok old on once one
    only open option or other our out over pass pick plan please prefer previous proceed project
    pull push put quick read ready redo remove repeat report rerun review right run same save say
    see send set should show simple skip slow so something soon start status step still stop
    sure take tell test tests than thank thanks that the their them then there these they thing
    this those though time to today together too try two under undo update up use using wait
    want was we well were what when where which while why will with work working would write
    wrong yeah yep yes yet you your
""".split())
READ_TOOLS = {"Read", "NotebookRead"}
EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z", re.I)
MEMORY_TYPES = {"user", "feedback", "project", "reference"}
UTC = timezone.utc


def mapping(value):
    return value if isinstance(value, dict) else {}


def string(value):
    return value if isinstance(value, str) else ""


def timestamp(value):
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def local_day(value):
    return value.astimezone().date() if value else None


def iso(value):
    return value.isoformat() if value else None


def positive_int(value):
    return value if type(value) is int and value >= 0 else 0


def file_date(info):
    birth = getattr(info, "st_birthtime", None)
    return datetime.fromtimestamp(birth if birth is not None else info.st_mtime, UTC)


def jsonl(path, issues, source):
    try:
        with path.open("rb") as handle:
            for line in handle:
                if line.isspace():
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    if issues is not None:
                        issues[source + "_malformed_lines"] += 1
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        if issues is not None:
            issues[source + "_unreadable_files"] += 1


def text_content(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    blocks = [block for block in content if isinstance(block, dict)]
    if any(block.get("type") == "tool_result" for block in blocks):
        return ""
    return "\n".join(
        string(block.get("text")) for block in blocks if block.get("type") == "text"
    )


def short_phrase(text):
    if len(text) > 100 or SENSITIVE.search(text) or re.search(r"[=<>|#$%^&*{}\[\]`]", text):
        return None
    words = [word.replace("'", "").replace("’", "") for word in WORDS.findall(text.lower())]
    if not 1 <= len(words) <= 4:
        return None
    if len(words) == 2 and words[0] in {"option", "step"} and re.fullmatch(r"[0-9]{1,3}", words[1]):
        return " ".join(words)
    if all(word in GENERIC_WORDS for word in words):
        return " ".join(words)
    return None


def safe_label(value):
    value = string(value)
    # Dotted versions and namespaced skill names are valid structured identifiers.
    if LABEL.fullmatch(value) and not OPAQUE.search(value) and not CREDENTIAL.search(value):
        return value
    return None


def project_label(cwd):
    name = os.path.basename(cwd)
    if (PROJECT_LABEL.fullmatch(name) and not SENSITIVE.search(name)
            and not OPAQUE.search(name) and not CREDENTIAL.search(name)):
        return name
    return None


def top(counter, limit, label="name", minimum=1):
    return [
        {label: name, "count": count}
        for name, count in sorted(counter.items(), key=lambda pair: (-pair[1], pair[0]))
        if count >= minimum
    ][:limit]


@dataclass
class Session:
    subagent: bool
    cwd: str = ""
    first: datetime = None
    last: datetime = None
    prompts: int = 0

    def touch(self, when):
        self.first = min(self.first, when) if self.first else when
        self.last = max(self.last, when) if self.last else when


class Wrapped:
    def __init__(self, year):
        self.year = year
        self.totals = Counter(dict.fromkeys(TOTALS, 0))
        self.months = [
            {"month": f"{year:04d}-{month:02d}", "sessions": 0, "prompts": 0, "tool_calls": 0}
            for month in range(1, 13)
        ]
        self.hours = [0] * 24
        self.weekdays = [0] * 7
        self.prompt_days = Counter()
        self.active = set()
        self.tools = Counter()
        self.skills = Counter()
        self.agents = Counter()
        self.read = set()
        self.edited = set()
        self.models = {}
        self.projects = set()
        self.project_sessions = Counter()
        self.project_prompts = Counter()
        self.phrases = Counter()
        self.politeness = Counter(dict.fromkeys(("please", "thanks", "lets_go", "question_prompts"), 0))
        self.first_claude = None
        self.longest = None
        self.issues = Counter()
        self.coverage = Counter(dict.fromkeys(
            ("transcript_sessions", "transcript_subagent_sessions", "index_only_sessions",
             "index_only_subagent_sessions", "index_overlaps_skipped"), 0
        ))

    def observe(self, session, when):
        day = when.astimezone()
        if self.first_claude is None or day.date() < self.first_claude:
            self.first_claude = day.date()
        if day.year != self.year:
            return None
        session.touch(when)
        self.active.add(day.date())
        return day

    def user(self, session, day, text, *, meta=False, compact=False, sidechain=False):
        if compact or text.lstrip().lower().startswith(CONTINUATION):
            self.totals["compactions"] += 1
            return
        if session.subagent or meta or sidechain or not text.strip() or WRAPPER.search(text):
            return
        if INTERRUPTION in text:
            self.totals["interruptions"] += 1
            return
        self.totals["human_prompts"] += 1
        self.months[day.month - 1]["prompts"] += 1
        self.hours[day.hour] += 1
        self.weekdays[day.weekday()] += 1
        self.prompt_days[day.date()] += 1
        session.prompts += 1
        phrase = short_phrase(text)
        if phrase:
            self.phrases[phrase] += 1
        self.politeness["please"] += bool(re.search(r"\bplease\b", text, re.I))
        self.politeness["thanks"] += bool(re.search(r"\b(?:thanks|thank\s+you|thx)\b", text, re.I))
        self.politeness["lets_go"] += bool(re.search(r"\blet['’]?s\s+go\b", text, re.I))
        self.politeness["question_prompts"] += "?" in text

    def assistant(self, day, model=None):
        self.totals["assistant_messages"] += 1
        model = safe_label(model)
        if model:
            current = iso(day.date())
            details = self.models.setdefault(
                model, {"id": model, "messages": 0, "first": current, "last": current}
            )
            details["messages"] += 1
            details["first"] = min(details["first"], current)
            details["last"] = max(details["last"], current)

    def tool(self, cwd, day, name, inputs):
        name = string(name)
        self.totals["tool_calls"] += 1
        self.months[day.month - 1]["tool_calls"] += 1
        if safe_label(name):
            self.tools[name] += 1
        if name == "Bash":
            self.totals["bash_commands"] += 1
        elif name == "Skill":
            skill = safe_label(inputs.get("skill") or inputs.get("name"))
            if skill:
                self.skills[skill] += 1
        elif name in {"Agent", "Task"}:
            agent = safe_label(inputs.get("subagent_type"))
            if agent:
                self.agents[agent] += 1
        elif name in READ_TOOLS or name in EDIT_TOOLS:
            path = string(inputs.get("file_path") or inputs.get("notebook_path") or inputs.get("path"))
            if path:
                path = os.path.expanduser(path)
                if not os.path.isabs(path):
                    if not cwd:
                        return
                    path = os.path.join(cwd, path)
                (self.read if name in READ_TOOLS else self.edited).add(os.path.normpath(path))

    def finish_session(self, session, source):
        if session.first is None:
            return
        category = "subagent_sessions" if session.subagent else "sessions"
        self.totals[category] += 1
        self.coverage[source + "_" + category] += 1
        if session.subagent:
            return
        first = local_day(session.first)
        self.months[first.month - 1]["sessions"] += 1
        if session.cwd:
            cwd = os.path.normpath(session.cwd)
            self.projects.add(cwd)
            name = project_label(cwd)
            if name:
                self.project_sessions[name] += 1
                self.project_prompts[name] += session.prompts
        elapsed = (session.last - session.first).total_seconds()
        candidate = (elapsed, session.prompts, -session.first.timestamp(), first)
        if self.longest is None or candidate > self.longest:
            self.longest = candidate

    def result(self):
        streak = longest_streak = 0
        previous = None
        for day in sorted(self.active):
            streak = streak + 1 if previous and (day - previous).days == 1 else 1
            longest_streak = max(longest_streak, streak)
            previous = day
        self.totals.update(
            files_read_unique=len(self.read), files_edited_unique=len(self.edited),
            active_days=len(self.active), longest_streak_days=longest_streak, projects=len(self.projects),
        )
        busy = min(self.prompt_days, key=lambda day: (-self.prompt_days[day], day), default=None)
        longest = self.longest
        return {
            "totals": dict(self.totals),
            "by_month": self.months,
            "by_hour": self.hours,
            "by_weekday": self.weekdays,
            "active_dates": sorted(iso(day) for day in self.active),
            "busiest_day": {"date": iso(busy), "prompts": self.prompt_days[busy]},
            "longest_session": {
                "date": iso(longest[3]) if longest else None,
                "minutes": int(longest[0] // 60) if longest else 0,
                "prompts": longest[1] if longest else 0,
            },
            "night_owl_share": sum(self.hours[:5]) / max(1, self.totals["human_prompts"]),
            "top_tools": top(self.tools, 12),
            "top_skills": top(self.skills, 8),
            "top_subagents": top(self.agents, 8),
            "models": sorted(self.models.values(), key=lambda model: (-model["messages"], model["id"])),
            "top_projects": [
                {"name": name, "sessions": count, "prompts": self.project_prompts[name]}
                for name, count in sorted(
                    self.project_sessions.items(),
                    key=lambda pair: (-pair[1], -self.project_prompts[pair[0]], pair[0]),
                )[:10]
            ],
            "short_prompts": top(self.phrases, 15, "text", minimum=3),
            "politeness": dict(self.politeness),
        }


def main_session_id(path):
    with closing(jsonl(path, None, "claude")) as rows:
        for row in rows:
            identity = string(row.get("sessionId") or row.get("session_id"))
            if identity:
                return identity
    return None


def scan_transcripts(claude, stats):
    known = set()
    inodes = set()
    projects = claude / "projects"
    files = []
    for pattern, subagent in (("*/*.jsonl", False), ("*/*/subagents/*.jsonl", True)):
        for path in projects.glob(pattern):
            try:
                info = path.stat()
                if path.is_file():
                    files.append((info.st_size, path, subagent, (info.st_dev, info.st_ino)))
            except OSError:
                stats.issues["claude_unreadable_files"] += 1

    for _, path, subagent, inode in sorted(files, reverse=True):
        file_id = f"{path.parent.parent.name}/{path.stem}" if subagent else path.stem
        if inode in inodes or (subagent, file_id) in known:
            continue
        inodes.add(inode)
        session = Session(subagent)
        session_id = None if subagent else main_session_id(path)
        if session_id and (False, session_id) in known:
            known.add((False, file_id))
            continue
        saw_activity = False
        assistant_usage = {}
        seen_rows = set()
        seen_tools = set()
        for row in jsonl(path, stats.issues, "claude"):
            kind = row.get("type")
            compact = bool(row.get("isCompactSummary"))
            if kind not in ("user", "assistant") and not compact:
                continue
            cwd = string(row.get("cwd"))
            if cwd and not session.cwd:
                session.cwd = cwd
            when = timestamp(row.get("timestamp"))
            if when is None:
                stats.issues["claude_undated_records"] += 1
                continue
            saw_activity = True
            day = stats.observe(session, when)
            if day is None:
                continue
            uuid = string(row.get("uuid"))
            if uuid:
                if uuid in seen_rows:
                    continue
                seen_rows.add(uuid)
            message = mapping(row.get("message"))
            content = message.get("content")
            if kind == "user" or compact:
                stats.user(session, day, text_content(content), meta=bool(row.get("isMeta")),
                           compact=compact, sidechain=bool(row.get("isSidechain")))
                continue
            message_id = string(message.get("id"))
            usage = mapping(message.get("usage"))
            tokens = tuple(positive_int(usage.get(field)) for field in TOKEN_FIELDS.values())
            previous = assistant_usage.get(message_id)
            if previous is None:
                stats.assistant(day, message.get("model"))
                previous = (0, 0, 0)
            for field, current, earlier in zip(TOKEN_FIELDS, tokens, previous):
                stats.totals[field] += max(0, current - earlier)
            if message_id:
                assistant_usage[message_id] = tuple(map(max, tokens, previous))
            for block in content if isinstance(content, list) else ():
                block = mapping(block)
                if block.get("type") != "tool_use":
                    continue
                tool_id = string(block.get("id"))
                if tool_id:
                    if tool_id in seen_tools:
                        continue
                    seen_tools.add(tool_id)
                stats.tool(cwd or session.cwd, day, block.get("name"), mapping(block.get("input")))

        if saw_activity:
            known.add((subagent, file_id))
            if session_id:
                known.add((False, session_id))
            stats.finish_session(session, "transcript")
    return known


def readonly_database(path):
    path = path.resolve()
    # A live WAL is readable when its sidecars already exist. Immutable mode prevents
    # SQLite from creating sidecars for an offline copy or a WAL-mode file without them.
    wal = Path(str(path) + "-wal")
    shm = Path(str(path) + "-shm")
    mode = "?mode=ro" if wal.is_file() and shm.is_file() else "?mode=ro&immutable=1"
    return closing(sqlite3.connect(path.as_uri() + mode, uri=True))


def columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def fields(available, names):
    return ", ".join(name if name in available else "NULL" for name in names)


def scan_index(path, known, stats):
    if path is None:
        return "not requested"
    if not path.is_file():
        return "missing"
    try:
        with readonly_database(path) as db:
            session_columns = columns(db, "sessions")
            if not {"id", "started_at"} <= session_columns:
                return "unsupported sessions schema"
            message_columns = columns(db, "messages")
            has_messages = {"session_id", "ts", "role"} <= message_columns
            selected = fields(session_columns, ("id", "source_file", "project_dir", "is_subagent",
                                                 "started_at", "ended_at"))
            message_fields = fields(message_columns, ("ts", "role", "tool_name", "content"))
            for sid, source_file, cwd, sub, start, end in db.execute(f"SELECT {selected} FROM sessions"):
                sid = string(sid)
                if not sid:
                    continue
                subagent = sub in (1, "1", True)
                source = Path(source_file) if isinstance(source_file, str) and source_file else None
                alias = (f"{source.parent.parent.name}/{source.stem}" if subagent else source.stem) if source else sid
                if (subagent, sid) in known or (subagent, alias) in known:
                    stats.coverage["index_overlaps_skipped"] += 1
                    continue
                known.update(((subagent, sid), (subagent, alias)))
                session = Session(subagent, string(cwd))
                for value in (start, end):
                    when = timestamp(value)
                    if when:
                        stats.observe(session, when)
                if has_messages:
                    sql = f"SELECT {message_fields} FROM messages WHERE session_id = ?"
                    for value, role, name, content in db.execute(sql, (sid,)):
                        if role not in ("user", "assistant", "tool") or (role == "tool" and not name):
                            continue
                        when = timestamp(value)
                        if when is None:
                            stats.issues["index_undated_records"] += 1
                            continue
                        day = stats.observe(session, when)
                        if day is None:
                            continue
                        if role == "user":
                            stats.user(session, day, string(content))
                        elif role == "assistant":
                            stats.assistant(day)
                        else:
                            try:
                                inputs = mapping(json.loads(content)) if isinstance(content, str) else {}
                            except (ValueError, RecursionError):
                                inputs = {}
                            stats.tool(session.cwd, day, name, inputs)
                stats.finish_session(session, "index_only")
            return "used" if has_messages else "used session metadata only"
    except (OSError, sqlite3.Error):
        stats.issues["index_read_errors"] += 1
        return "read error (may contain partial results)"


def frontmatter(handle):
    if handle.readline(4096).strip().lstrip("\ufeff") != "---":
        return {}
    top_level = {}
    metadata = {}
    in_metadata = False
    for _ in range(200):
        line = handle.readline(8192)
        if not line:
            break
        if line.strip() in {"---", "..."}:
            return {**metadata, **top_level}
        match = re.match(r"^( *)([\w-]+):\s*(.*?)\s*$", line)
        if not match:
            continue
        indent, key, value = match.groups()
        if not indent:
            in_metadata = key == "metadata"
        if (not indent or in_metadata) and key in {"type", "date", "created", "created_at", "created-at"}:
            scalar = value.split(" #", 1)[0].strip().strip("'\"")
            if scalar:
                (metadata if indent else top_level)[key] = scalar
    return {}


def memory_stats(claude, issues):
    identities = set()
    types = Counter()
    months = Counter()
    first = None
    for path in (claude / "projects").glob("*/memory/*.md"):
        if path.name == "MEMORY.md":
            continue
        try:
            info = path.stat()
            identity = (info.st_dev, info.st_ino)
            if identity in identities or not path.is_file():
                continue
            with path.open(encoding="utf-8", errors="replace") as handle:
                metadata = frontmatter(handle)
        except OSError:
            issues["memory_unreadable_files"] += 1
            continue
        identities.add(identity)
        kind = metadata.get("type", "").lower()
        types[kind if kind in MEMORY_TYPES else "unknown"] += 1
        day = None
        for field in ("created_at", "created-at", "created", "date"):
            value = metadata.get(field)
            if value:
                try:
                    day = date.fromisoformat(value)
                except ValueError:
                    day = local_day(timestamp(value))
                if day:
                    break
        if day is None:
            day = local_day(file_date(info))
        first = min(first, day) if first else day
        months[day.isoformat()[:7]] += 1
    return {
        "count": sum(types.values()),
        "by_type": dict(sorted(types.items())),
        "first_date": iso(first),
        "by_month": [{"month": month, "count": count} for month, count in sorted(months.items())],
        "corrections": types["feedback"],
    }


def config_stats(claude, issues):
    result = {
        "skills": sum(path.is_file() for path in (claude / "skills").glob("*/SKILL.md")),
        "agents": sum(path.is_file() for path in (claude / "agents").glob("*.md")),
        "hooks_registered": 0,
        "commits": 0,
        "first_commit": None,
    }
    settings = claude / "settings.json"
    if settings.is_file():
        try:
            with settings.open(encoding="utf-8") as handle:
                hooks = mapping(mapping(json.load(handle)).get("hooks"))
            for matchers in hooks.values():
                for matcher in matchers if isinstance(matchers, list) else ():
                    entries = mapping(matcher).get("hooks")
                    for hook in entries if isinstance(entries, list) else ():
                        command = mapping(hook).get("command")
                        if isinstance(command, str) and command.strip():
                            result["hooks_registered"] += 1
        except (OSError, ValueError, RecursionError):
            issues["settings_read_errors"] += 1
    if not (claude / ".git").exists():
        return result
    # Only numeric commit dates go to stdout. git never fetches missing objects.
    env = {
        key: value for key, value in os.environ.items()
        if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE"}
    }
    env.update(GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="")
    try:
        with subprocess.Popen(
            ["git", "--no-pager", "-C", str(claude), "log", "--format=%ct"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env,
        ) as process:
            count = 0
            earliest = None
            for line in process.stdout:
                value = line.strip()
                if re.fullmatch(r"-?\d{1,12}", value):
                    seconds = int(value)
                    count += 1
                    earliest = min(earliest, seconds) if earliest is not None else seconds
            if process.wait() == 0 and earliest is not None:
                result["commits"] = count
                result["first_commit"] = iso(local_day(datetime.fromtimestamp(earliest, UTC)))
            else:
                issues["git_log_unavailable"] += 1
    except (OSError, OverflowError, ValueError):
        issues["git_log_unavailable"] += 1
    return result


def codex_stats(home, issues):
    sessions = set()
    models = set()
    first = last = None
    for path in (home / ".codex" / "sessions").rglob("*.jsonl"):
        session_id = None
        start = end = None
        for row in jsonl(path, issues, "codex"):
            kind = row.get("type")
            payload = mapping(row.get("payload"))
            if kind == "session_meta" and not session_id:
                session_id = string(payload.get("id") or payload.get("session_id")) or None
            if kind in {"session_meta", "turn_context", "event_msg", "response_item"}:
                model = safe_label(payload.get("model") or row.get("model"))
                if model:
                    models.add(model)
            when = timestamp(row.get("timestamp") or payload.get("timestamp"))
            if when:
                start = min(start, when) if start else when
                end = max(end, when) if end else when
        if start is None:
            continue
        sessions.add(session_id or path.stem)
        first = min(first, start) if first else start
        last = max(last, end) if last else end
    # Older Codex sessions are archived as .jsonl.zst; count them by the id and date in the filename.
    zst_days = []
    for path in (home / ".codex" / "sessions").rglob("rollout-*.jsonl.zst"):
        m = re.match(r"rollout-(\d{4})-(\d{2})-(\d{2})T[\d-]+-([0-9a-f-]{36})\.jsonl\.zst$", path.name)
        if not m:
            continue
        if m.group(4) not in sessions:
            sessions.add(m.group(4))
            zst_days.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
    first_day, last_day = local_day(first), local_day(last)
    if zst_days:
        first_day = min([d for d in (first_day, min(zst_days)) if d])
        last_day = max([d for d in (last_day, max(zst_days)) if d])
    return {
        "sessions": len(sessions), "first_date": iso(first_day), "last_date": iso(last_day),
        "models": sorted(models),
        "method": "Unique session_meta IDs in Codex session JSONL, plus archived .jsonl.zst sessions counted by the id and date in their filenames.",
    }


def gemini_cli_header(path):
    # Gemini CLI writes these scalar fields ahead of the potentially large messages array.
    with path.open(encoding="utf-8", errors="replace") as handle:
        header = handle.read(65536)
    header = re.split(r'"messages"\s*:', header, maxsplit=1)[0]
    values = {}
    for key, value in re.findall(r'"(sessionId|startTime|lastUpdated)"\s*:\s*"([^"\\]{1,100})"', header):
        values.setdefault(key, value)
    return values


def gemini_stats(home, issues):
    root = home / ".gemini"
    conversations = {}
    cli = set()
    antigravity = set()

    def record(identity, start, end):
        if not identity:
            return
        identity = identity.lower()
        old_start, old_end = conversations.get(identity, (None, None))
        starts = [value for value in (old_start, start) if value and value.year > 1]
        ends = [value for value in (old_end, end, start) if value and value.year > 1]
        conversations[identity] = (min(starts, default=None), max(ends, default=None))

    for path in (root / "tmp").glob("*/chats/session-*.json"):
        try:
            header = gemini_cli_header(path)
            start = timestamp(header.get("startTime")) or file_date(path.stat())
            end = timestamp(header.get("lastUpdated"))
        except OSError:
            issues["gemini_unreadable_files"] += 1
            continue
        identity = (header.get("sessionId") or path.stem).lower()
        cli.add(identity)
        record(identity, start, end)

    for app in ("antigravity", "antigravity-cli", "antigravity-ide"):
        directory = root / app
        for path in (directory / "conversations").glob("*"):
            if path.suffix not in {".pb", ".db"} or not UUID.fullmatch(path.stem):
                continue
            try:
                if not path.is_file():
                    continue
                info = path.stat()
            except OSError:
                issues["gemini_unreadable_files"] += 1
                continue
            identity = path.stem.lower()
            antigravity.add(identity)
            record(identity, file_date(info), datetime.fromtimestamp(info.st_mtime, UTC))
        summary = directory / "conversation_summaries.db"
        if not summary.is_file():
            continue
        try:
            with readonly_database(summary) as db:
                names = columns(db, "conversation_summaries")
                if not {"conversation_id", "step_count"} <= names:
                    issues["gemini_unsupported_summary_schema"] += 1
                    continue
                dates = fields(names, ("last_user_input_time", "last_modified_time"))
                for identity, user_time, modified in db.execute(
                    f"SELECT conversation_id, {dates} FROM conversation_summaries WHERE step_count > 0"
                ):
                    if not UUID.fullmatch(string(identity)):
                        continue
                    identity = identity.lower()
                    antigravity.add(identity)
                    user_time, modified = timestamp(user_time), timestamp(modified)
                    start = min((value for value in (user_time, modified) if value and value.year > 1),
                                default=None)
                    record(identity, start, modified)
        except (OSError, sqlite3.Error):
            issues["gemini_summary_read_errors"] += 1

    first = min((start for start, _ in conversations.values() if start), default=None)
    last = max((end for _, end in conversations.values() if end), default=None)
    return {
        "conversations": len(conversations), "first_date": iso(local_day(first)), "last_date": iso(local_day(last)),
        "gemini_cli_conversations": len(cli), "antigravity_conversations": len(antigravity),
        "method": (
            "Unique IDs across Gemini CLI chat records, Antigravity conversation files and positive-step "
            "summary rows. First date uses CLI startTime, filesystem birth time or mtime, and earliest "
            "available summary activity for Antigravity. Backup and implicit stores are excluded."
        ),
    }


def lanes_done(home, issues):
    count = 0
    visited = set()
    skip = {"Library", "node_modules", ".git"}

    def walk_error(_error):
        issues["lanes_unreadable_directories"] += 1

    for dirname, dirs, _files in os.walk(home, onerror=walk_error):
        directory = Path(dirname)
        depth = len(directory.relative_to(home).parts)
        dirs[:] = [name for name in dirs if name not in skip]
        if depth >= 3:
            children = dirs[:]
            dirs.clear()
        else:
            children = dirs
        if directory.name != "lanes" or not 1 <= depth <= 3:
            continue
        for name in children:
            lane = directory / name
            report = lane / "report.md"
            try:
                if lane.is_symlink() or not report.is_file():
                    continue
                info = lane.stat()
                identity = (info.st_dev, info.st_ino)
                if identity in visited:
                    continue
                visited.add(identity)
                with report.open("rb") as handle:
                    handle.seek(max(0, report.stat().st_size - 64))
                    lines = handle.read(64).splitlines()
                count += bool(lines and lines[-1] == b"LANE DONE")
            except OSError:
                issues["lanes_unreadable_reports"] += 1
    return count


SOURCES = {
    "generated": "Machine-local date of the run.",
    "year": "Requested calendar year, defaulting to the current local year.",
    "birth": "Earliest local Claude transcript/index activity, Claude config git commit or directory birth time.",
    "days_together": "Calendar days elapsed from birth to the machine-local run date.",
    "totals.sessions": "Distinct main sessions with timestamped activity in the year, including index-only sessions.",
    "totals.subagent_sessions": "Distinct nested transcripts or index sessions, keyed by parent and agent file.",
    "totals.human_prompts": "Main-session human user rows passing text, wrapper and marker filters.",
    "totals.assistant_messages": "Transcript message IDs, with row fallback, plus flattened index assistant rows.",
    "totals.tool_calls": "Assistant tool_use blocks, deduped by tool ID per session, plus named index tool rows.",
    "totals.bash_commands": "Bash tool calls. Shell statements inside a single call are counted together.",
    "totals.files_edited_unique": "Distinct normalized paths from Edit, MultiEdit, Write and NotebookEdit inputs.",
    "totals.files_read_unique": "Distinct normalized paths from Read and NotebookRead inputs.",
    "totals.output_tokens": "Maximum reported output_tokens per transcript assistant message, summed across messages.",
    "totals.input_tokens": "Maximum reported input_tokens per transcript assistant message, summed across messages.",
    "totals.cache_read_tokens": "Maximum reported cache_read_input_tokens per transcript assistant message, summed across messages.",
    "totals.interruptions": "Main user rows containing the Claude user-interruption marker.",
    "totals.compactions": "Rows flagged isCompactSummary or beginning with Claude's continuation-summary text.",
    "totals.active_days": "Distinct local dates of timestamped main or subagent conversation activity.",
    "totals.longest_streak_days": "Longest consecutive sequence of active local dates within the chosen year.",
    "totals.projects": "Distinct normalized session working directories for main sessions.",
    "by_month": "Main sessions by first in-year activity, prompts and tool calls by event date.",
    "by_hour": "Human prompts by local hour, using each timestamp's local UTC offset.",
    "by_weekday": "Human prompts by local weekday, Monday first.",
    "busiest_day": "Local date with the most human prompts, earliest date on ties.",
    "longest_session": "Main session with the largest in-year activity span, floored to whole minutes.",
    "night_owl_share": "Human prompts in local hours 00 through 04 divided by all human prompts.",
    "top_tools": "Tool calls grouped by safe tool name, limited to 12.",
    "top_skills": "Skill calls grouped by skill input, limited to eight.",
    "top_subagents": "Agent and Task calls grouped by subagent_type input, limited to eight.",
    "models": "Distinct assistant messages by transcript model and their first and last local dates.",
    "top_projects": "Main sessions and prompts grouped by safe working-directory basename, limited to 10.",
    "short_prompts": "Repeated generic one-to-four-word prompts, lowercased with punctuation removed.",
    "politeness": "Human prompts containing please, thanks variants, let's go variants or a question mark.",
    "memory": "Lifetime inode-deduped memory Markdown files, frontmatter types and dates with filesystem fallback.",
    "config": "Current skill, agent and command-hook counts plus reachable local Claude config git history.",
    "coworkers.codex": "Lifetime local Codex session records and visible model IDs.",
    "coworkers.gemini": "Lifetime Gemini CLI and Antigravity conversation records and date evidence.",
    "coworkers.lanes_done": "Lane folders through home depth four with an exact final report.md marker.",
    "coverage": "In-year session contributions by source, overlap skips and counts of recoverable input issues.",
}


def build_stats(home, year, index_db=None, today=None):
    today = today or date.today()
    claude = home / ".claude"
    stats = Wrapped(year)
    known = scan_transcripts(claude, stats)
    index_status = scan_index(index_db, known, stats)
    memory = memory_stats(claude, stats.issues)
    config = config_stats(claude, stats.issues)
    candidates = []
    if stats.first_claude:
        candidates.append((stats.first_claude, "first dated Claude transcript or index activity"))
    if config["first_commit"]:
        candidates.append((date.fromisoformat(config["first_commit"]), "first reachable Claude config git commit"))
    try:
        born = getattr(claude.stat(), "st_birthtime", None)
        if born is not None:
            candidates.append((local_day(datetime.fromtimestamp(born, UTC)), "Claude directory birth time"))
    except OSError:
        pass
    birth, source = min(candidates, key=lambda item: item[0], default=(None, "no dated Claude evidence"))
    coworkers = {
        "codex": codex_stats(home, stats.issues),
        "gemini": gemini_stats(home, stats.issues),
        "lanes_done": lanes_done(home, stats.issues),
    }
    return {
        "generated": iso(today),
        "year": year,
        "birth": {"date": iso(birth), "source": source},
        "days_together": max(0, (today - birth).days) if birth else 0,
        **stats.result(),
        "memory": memory,
        "config": config,
        "coworkers": coworkers,
        "coverage": {**stats.coverage, "index_status": index_status, "issues": dict(sorted(stats.issues.items()))},
        "sources": SOURCES,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, default=date.today().year, help="local calendar year to include")
    parser.add_argument("--index-db", type=Path, help="optional read-only conversation index SQLite file")
    parser.add_argument("--out", type=Path, default=Path("stats.json"), help="destination JSON file")
    args = parser.parse_args()
    if not 1 <= args.year <= 9999:
        parser.error("--year must be between 1 and 9999")
    home = Path.home()
    index_db = args.index_db.expanduser() if args.index_db else None
    out = args.out.expanduser()
    resolved = out.resolve()
    if any((home / name).resolve() in (resolved, *resolved.parents)
           for name in (".claude", ".codex", ".gemini")) or (
        index_db and resolved == index_db.resolve()
    ):
        parser.error("--out must be outside the input stores and must differ from --index-db")
    result = build_stats(home, args.year, index_db)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=out.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(result, handle, ensure_ascii=True, indent=2)
            handle.write("\n")
        os.replace(temporary, out)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
