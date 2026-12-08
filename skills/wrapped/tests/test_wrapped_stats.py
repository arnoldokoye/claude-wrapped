from contextlib import closing
from datetime import date
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from wrapped_stats import build_stats, project_label, safe_label, short_phrase


HERE = Path(__file__).resolve().parent


class WrappedStatsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.claude = self.home / ".claude"
        self.projects = self.claude / "projects"
        self.project = self.projects / "project"
        shutil.copytree(HERE / "fixtures", self.projects)
        previous = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()

        def restore_timezone():
            if previous is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous
            time.tzset()

        self.addCleanup(restore_timezone)

    def stats(self, index=None, year=2026):
        return build_stats(self.home, year, index, today=date(2026, 12, 8))

    def test_prompts_tools_and_transcript_deduplication(self):
        duplicate = self.projects / "duplicate"
        duplicate.mkdir()
        shutil.copyfile(self.project / "main.jsonl", duplicate / "renamed.jsonl")
        result = self.stats()
        totals = result["totals"]
        self.assertEqual(
            {name: totals[name] for name in (
                "sessions", "subagent_sessions", "human_prompts", "assistant_messages", "tool_calls",
                "bash_commands", "files_read_unique", "files_edited_unique", "input_tokens",
                "output_tokens", "cache_read_tokens", "interruptions", "compactions", "active_days"
            )},
            dict(sessions=1, subagent_sessions=1, human_prompts=4, assistant_messages=2,
                 tool_calls=7, bash_commands=1, files_read_unique=1, files_edited_unique=1,
                 input_tokens=7, output_tokens=27, cache_read_tokens=11, interruptions=1,
                 compactions=2, active_days=1),
        )
        self.assertEqual(result["by_hour"][20], 4)
        self.assertEqual(result["by_weekday"][6], 4)
        self.assertEqual(result["busiest_day"], {"date": "2026-01-04", "prompts": 4})
        self.assertEqual(result["longest_session"], {"date": "2026-01-04", "minutes": 14, "prompts": 4})
        self.assertEqual(result["short_prompts"], [{"text": "please go", "count": 3}])
        self.assertEqual(result["politeness"], dict(please=3, thanks=1, lets_go=1, question_prompts=1))
        self.assertEqual(result["top_skills"], [{"name": "example-skill", "count": 1}])
        self.assertEqual(result["top_subagents"], [{"name": "Explore", "count": 1}])
        self.assertEqual(result["models"][0]["messages"], 2)
        self.assertEqual(result["top_projects"], [{"name": "demo", "sessions": 1, "prompts": 4}])
        output = json.dumps(result)
        for private in ("/example/", "notes.txt", "arbitrary private content", "Private historical recap"):
            self.assertNotIn(private, output)

    def test_index_extends_history_and_dedupes_both_session_kinds(self):
        path = self.home / "test-index.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE sessions (id TEXT PRIMARY KEY, source_file TEXT, project_dir TEXT,
                                       is_subagent INT, started_at TEXT, ended_at TEXT);
                CREATE TABLE messages (session_id TEXT, ts TEXT, role TEXT, tool_name TEXT, content TEXT);
            """)
            old = "2026-01-02T12:00:00Z"
            new = "2026-01-05T01:00:00Z"
            db.executemany("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?)", [
                ("main", "/archive/main.jsonl", "/example/demo", 0, new, new),
                ("main/agent-review", "/archive/main/subagents/agent-review.jsonl", "/example/demo", 1, new, new),
                ("older", "/archive/older.jsonl", "/older/history", 0, old, old),
                ("prior-year", None, None, 0, "2025-12-31T22:00:00Z", None),
            ])
            db.executemany("INSERT INTO messages VALUES (?, ?, ?, ?, ?)", [
                ("main", new, "user", None, "duplicate"),
                ("main/agent-review", new, "tool", "Bash", "{}"),
                ("older", old, "user", None, "older user message"),
                ("older", old, "assistant", None, "older assistant message"),
                ("older", old, "tool", "Bash", "{}"),
                ("older", old, "tool", None, "tool result"),
            ])
        before = path.read_bytes()
        result = self.stats(path)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(result["coverage"]["index_overlaps_skipped"], 2)
        self.assertEqual(result["coverage"]["index_only_sessions"], 1)
        self.assertEqual(result["totals"]["sessions"], 2)
        self.assertEqual(result["totals"]["subagent_sessions"], 1)
        self.assertEqual(result["totals"]["human_prompts"], 5)
        self.assertEqual(result["totals"]["assistant_messages"], 3)
        self.assertEqual(result["totals"]["tool_calls"], 8)
        self.assertEqual(result["by_month"][0]["sessions"], 2)
        self.assertEqual(result["birth"]["date"], "2025-12-31")

    def test_memory_config_and_optional_sources(self):
        memory = self.project / "memory"
        memory.mkdir()
        (memory / "note.md").write_text("---\nmetadata:\n  type: 'feedback'\n  created_at: 2026-01-02\n---\nprivate\n")
        (memory / "MEMORY.md").write_text("index\n")
        alias = self.projects / "alias"
        alias.mkdir()
        (alias / "memory").symlink_to(memory, target_is_directory=True)
        skill = self.claude / "skills" / "sample"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").touch()
        (self.claude / "settings.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "example"}, {"type": "prompt", "prompt": "example"}
        ]}]}}))
        result = self.stats(self.home / "missing.db")
        self.assertEqual(result["memory"], {
            "count": 1, "by_type": {"feedback": 1}, "first_date": "2026-01-02",
            "by_month": [{"month": "2026-01", "count": 1}], "corrections": 1,
        })
        self.assertEqual(result["config"]["skills"], 1)
        self.assertEqual(result["config"]["hooks_registered"], 1)
        self.assertEqual(result["coverage"]["index_status"], "missing")
        self.assertEqual(result["coworkers"]["codex"]["sessions"], 0)
        self.assertEqual(result["coworkers"]["gemini"]["conversations"], 0)

    def test_local_year_boundary_and_dst(self):
        path = self.project / "boundary.jsonl"
        with path.open("w") as handle:
            for when in ("2026-01-01T04:59:00Z", "2026-01-01T05:00:00Z", "2026-07-04T04:00:00Z"):
                handle.write(json.dumps({"type": "user", "sessionId": "boundary", "timestamp": when,
                                         "message": {"content": "go"}}) + "\n")
        current = self.stats()
        self.assertEqual(current["totals"]["sessions"], 2)
        self.assertEqual(current["by_hour"][0], 2)
        self.assertEqual(current["night_owl_share"], 2 / 6)
        prior = self.stats(year=2025)
        self.assertEqual(prior["by_month"][11]["sessions"], 1)
        self.assertEqual(prior["by_hour"][23], 1)

    def test_short_prompt_privacy_and_lane_marker(self):
        for text in ("hello@example.test", "use 1234", "https://example.test", "read ./notes",
                     "read notes.txt", "read.a", "my credential", "could you please go now", "use AB123CD"):
            self.assertIsNone(short_phrase(text))
        for token in ("AKIAABCDEFGHIJKLMNOP", "eyJhbGciOiJIUz", "ghp_ABCDEFGHIJKLMNO"):
            self.assertIsNone(safe_label(token))
            self.assertIsNone(project_label("/example/" + token))
        self.assertEqual(short_phrase("Option 2!"), "option 2")
        for relative, content in (
            ("Applications/work/lanes/good", "report\nLANE DONE\n"),
            ("Applications/work/lanes/blank-line", "report\nLANE DONE\n\n"),
            ("Applications/work/lanes/prefix", "report\n" + "x" * 100 + "LANE DONE\n"),
            ("Library/work/lanes/excluded", "LANE DONE\n"),
            ("a/b/c/lanes/too-deep", "LANE DONE\n"),
        ):
            lane = self.home / relative
            lane.mkdir(parents=True)
            (lane / "report.md").write_text(content)
        self.assertEqual(self.stats()["coworkers"]["lanes_done"], 1)


if __name__ == "__main__":
    unittest.main()
