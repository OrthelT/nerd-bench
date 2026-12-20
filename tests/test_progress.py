import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from nerd_bench.config import RunRecord, RunScoreSummary
from nerd_bench.progress import Activity


class ProgressTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "session.jsonl"
        self.run_record = RunRecord(
            1,
            "codex-v1",
            "codex",
            "Codex",
            "codex",
            tmp.name,
            tmp.name,
            tmp.name,
            "",
            launched_at="2026-12-20T10:00:00Z",
            extra={"auto": {"status": "analysis"}},
        )
        self.monitor = Activity()
        paths = patch("nerd_bench.progress.session_paths", return_value=[self.path])
        paths.start()
        self.addCleanup(paths.stop)

    def test_partial_lines_and_repeated_frames(self):
        from nerd_bench.ui import PROMPT_1

        def line(item):
            return (
                json.dumps(
                    dict(timestamp=self.run_record.launched_at, type="event_msg", payload=dict(item=item))
                )
                + "\n"
            )

        start = line(dict(type="UserMessage", content=[dict(text=PROMPT_1)]))
        tool = line(dict(type="McpToolCall", server="wcapi", tool="get_fit", arguments={"private": "hidden"}))
        self.path.write_text(tool + start + tool + tool[:20])
        self.monitor.refresh(self.run_record)
        self.assertEqual(self.monitor.tools.total(), 1)
        with self.path.open("a") as out:
            out.write(tool[20:])
        for _ in range(3):
            self.monitor.refresh(self.run_record)
        lines = "\n".join(self.monitor.lines(self.run_record, self.monitor.last + 65))
        self.assertIn("Step 2/6", lines)
        self.assertIn("01:05 ago", lines)
        self.assertIn("wcapi.get_fit  ×2", lines)
        self.assertNotIn("hidden", lines)
        self.assertNotIn(PROMPT_1, lines)

    def test_claude_session_and_retry(self):
        from nerd_bench.ui import PROMPT_1

        run = self.run_record
        run.kind = "claude"
        user = dict(
            type="user", cwd=run.workspace_dir, timestamp=run.launched_at, message=dict(content=PROMPT_1)
        )
        tool = dict(
            user,
            type="assistant",
            message=dict(
                content=[
                    dict(type="tool_use", name="mcp__wcapi__list_doctrines"),
                    dict(type="tool_use", name="Bash", input={"command": "hidden"}),
                ]
            ),
        )
        self.path.write_text("\n".join(map(json.dumps, [user, dict(tool, isSidechain=True), tool])) + "\n")
        self.monitor.refresh(run)
        self.assertEqual(self.monitor.tools.total(), 2)
        state = run.extra["auto"]
        state.update(status="attention", pending="check", reason="Failed login")
        self.assertIn("Failed login", "\n".join(self.monitor.lines(run, self.monitor.last)))
        state.update(status="website", phase_started=run.launched_at, analysis_score=9)
        lines = "\n".join(self.monitor.lines(run, self.monitor.last + 45))
        self.assertNotIn("Failed login", lines)
        self.assertNotIn("hidden", lines)
        self.assertIn("Step 4/6", lines)
        self.assertIn("00:45", lines)
        self.assertIn("9/12", lines)
        run.score = RunScoreSummary(9, 7, 16, "judge")
        self.assertIn("Scored 16/20", "\n".join(self.monitor.lines(run, self.monitor.last)))
