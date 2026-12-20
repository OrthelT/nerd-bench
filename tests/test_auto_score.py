import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from nerd_bench import cockpit_ui
from nerd_bench.auto_score import auto_score
from nerd_bench.config import BenchConfig, RunRecord, exclusive, load_config, save_config
from nerd_bench.recordings import find_recording
from nerd_bench.turns import _freshness
from nerd_bench.ui import CONNECTION_CHECK_PROMPT, ORIGINAL_ANALYSIS, PROMPT_1, PROMPT_2

AGENT = """
import json, sys
from pathlib import Path

def emit(kind, **args):
    print(json.dumps(dict(type=kind, **args)))

prompt = sys.stdin.read()
with open("prompts", "a") as f:
    print(json.dumps([prompt, sys.argv]), file=f)
step = len(Path("prompts").read_text().splitlines())
thread = "check" if step == 1 else "test"
reply = ["five correct timestamps", "complete answer", "Delivered website.html"][step - 1]
if step == 3:
    assert Path("../outputs/grade1.json").exists()
    Path("analysis.md").write_text("revised")
    Path("website.html").write_text("<button onclick='this.remove()'>Visible report</button>")
tables = [dict(table=str(n), updated_at="2026-11-28T00:00Z") for n in range(5)]
content = [dict(type="text", text=json.dumps(dict(tables=tables)))]
tool = "get_freshness" if step == 1 else "list_doctrines"
if Path(sys.argv[0]).name == "codex":
    emit("thread.started", thread_id=thread)
    emit("turn.started")
    emit("item.completed", item=dict(type="mcp_tool_call", server="wcapi", tool=tool,
         arguments={}, status="completed", result=dict(content=content)))
    emit("item.completed", item=dict(type="agent_message", text=reply))
    emit("turn.completed")
else:
    emit("assistant", message=dict(content=[dict(type="tool_use", id="id", name="mcp__wcapi__"+tool, input={})]))
    emit("user", message=dict(content=[dict(type="tool_result", tool_use_id="id", content=content)]))
    emit("result", session_id=thread, result=reply, subtype="success")
"""

JUDGE = """
import json, sys
from pathlib import Path

prompt = sys.stdin.read()
schema, _ = json.JSONDecoder().raw_decode(prompt.split("## Required JSON Output Schema\\n")[1])
keys = schema["properties"]["criteria"]["required"]
with open(Path(__file__).with_name("judgments"), "a") as f:
    print(json.dumps(prompt), file=f)
print(json.dumps(dict(criteria={k: dict(score=2, evidence="e", rationale="r") for k in keys},
                      flags=[], summary="private judge feedback")))
"""


class AutoTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for exe, script in (("claude", AGENT), ("codex", AGENT), ("judge", JUDGE)):
            path = self.base / "bin" / exe
            path.parent.mkdir(exist_ok=True)
            path.write_text(f"#!{sys.executable}\n" + script)
            path.chmod(0o755)
        env = patch.dict(
            os.environ,
            {
                "NERD_BENCH_CONFIG": str(self.base / "config.json"),
                "NERD_BENCH_EVALUATOR_CMD": str(self.base / "bin" / "judge"),
                "PATH": str(self.base / "bin") + os.pathsep + os.environ["PATH"],
            },
        )
        env.start()
        self.addCleanup(env.stop)
        cfg = BenchConfig(str(self.base), default_evaluator="custom-cmd", default_evaluator_model="fixed")
        for key in ("codex", "claude"):
            root = self.base / key / "v1"
            (root / "wcapi").mkdir(parents=True)
            record = RunRecord(
                1,
                key + "-v1",
                key,
                key.title(),
                key,
                str(root),
                str(root / "wcapi"),
                str(root),
                "mcp.json",
                model_tested="hidden-model",
            )
            cfg.register_run(record)
        save_config(cfg)
        self.run1 = cfg.find_run_by_id("codex-v1")
        self.root = Path(self.run1.run_dir)
        self.viewer = patch(
            "nerd_bench.auto_score.review_websites", return_value=([{"frame": "viewer evidence"}], ())
        )
        self.viewer.start()
        self.addCleanup(self.viewer.stop)

    def test_adapters_staging_and_idempotence(self):
        for key in ("codex", "claude"):
            run = load_config().find_run_by_id(key + "-v1")
            with self.subTest(key=key):
                result = auto_score(run)
                auto_score(run)
                prompts = [
                    json.loads(row) for row in Path(run.workspace_dir, "prompts").read_text().splitlines()
                ]
                self.assertEqual([p for p, _ in prompts], [CONNECTION_CHECK_PROMPT, PROMPT_1, PROMPT_2])
                self.assertIn("test", prompts[2][1])
                self.assertEqual(
                    (result.analysis_score, result.website_score, result.total_score), (12, 8, 20)
                )
                self.assertEqual(Path(run.run_dir, "outputs/analysis.md").read_text(), "complete answer")
                current = load_config().find_run_by_id(run.run_id)
                self.assertIn("private judge feedback", cockpit_ui.details(current))
                self.assertEqual(
                    json.loads(Path(run.run_dir, "run.json").read_text())["score"]["total_score"], 20
                )
        judgments = [json.loads(x) for x in (self.base / "bin" / "judgments").read_text().splitlines()]
        self.assertEqual(len(judgments), 4)
        for i, prompt in enumerate(judgments):
            self.assertIn("list_doctrines", prompt)
            self.assertIn("complete answer", prompt)
            self.assertNotIn("hidden-model", prompt)
            self.assertEqual("viewer evidence" in prompt, i % 2 == 1)

    def test_invalid_judge_needs_explicit_retry(self):
        with patch("nerd_bench.auto_score.run_evaluator_cli", return_value="not json"):
            with self.assertRaises(RuntimeError):
                auto_score(self.run1)
        with self.assertRaises(RuntimeError):
            auto_score(self.run1)
        self.assertFalse((self.base / "bin" / "judgments").exists())
        self.assertEqual(auto_score(self.run1, retry=True).total_score, 20)

    def test_no_scoring_on_question_or_ambiguous_delivery(self):
        for reply in ("Can I publish?", "https://example.org", "Done"):
            with self.subTest(reply=reply), TemporaryDirectory() as d:
                run = self.run1
                run.run_dir = run.workspace_dir = d
                cfg = BenchConfig(
                    str(self.base), default_evaluator="custom-cmd", default_evaluator_model="fixed"
                )
                cfg.register_run(run)
                save_config(cfg)
                turns = [
                    dict(thread="check", freshness={"ok": True}),
                    dict(thread="test", reply="analysis", tools=[]),
                    dict(reply=reply),
                ]
                with (
                    patch("nerd_bench.auto_score.run_turn", side_effect=turns),
                    self.assertRaises(RuntimeError),
                ):
                    auto_score(run)
                self.assertFalse(Path(d, "score.json").exists())
                self.assertEqual(load_config().find_run_by_id(run.run_id).status_label, "attention")

    def test_explicit_nondelivery(self):
        turns = [
            dict(thread="check", freshness={"ok": True}),
            dict(thread="test", reply="analysis", tools=[]),
            dict(reply="I could not build a website."),
        ]
        with patch("nerd_bench.auto_score.run_turn", side_effect=turns):
            result = auto_score(self.run1)
        self.assertEqual(result.total_score, 12)
        self.assertIn("missing_website", result.flags)

    def test_blocked_freshness(self):
        for stamps in (["2026-11-28"] * 4, ["2026-11-28"] * 4 + ["2026-11-27"]):
            rows = [dict(table=str(i), updated_at=d) for i, d in enumerate(stamps)]
            self.assertFalse(
                _freshness(dict(content=[dict(type="text", text=json.dumps(dict(tables=rows)))]))
            )
        with patch(
            "nerd_bench.auto_score.run_turn", return_value=dict(reply="five dates", freshness={})
        ) as turn:
            with self.assertRaises(RuntimeError):
                auto_score(self.run1)
            self.assertEqual(turn.call_count, 1)
        self.assertEqual(load_config().find_run_by_id("codex-v1").status_label, "blocked")
        self.assertFalse((self.root / "score.json").exists())

    def test_concurrent_registry_and_claim(self):
        stale = load_config()
        with exclusive(self.root / ".score.lock"), self.assertRaises(RuntimeError):
            auto_score(self.run1)
        auto_score(self.run1)
        stale.find_run_by_id("claude-v1").mark_launched()
        save_config(stale)
        self.assertTrue(load_config().find_run_by_id("claude-v1").is_used)
        self.assertIsNotNone(load_config().find_run_by_id("codex-v1").score)

    def test_recover_legacy_session(self):
        folder = self.root / "codex-home/sessions"
        folder.mkdir(parents=True)
        events = [
            dict(type="session_meta", payload=dict(cwd=self.run1.workspace_dir)),
            dict(
                type="response_item",
                timestamp=self.run1.created_at,
                payload=dict(type="message", role="user", content=[dict(text=ORIGINAL_ANALYSIS)]),
            ),
            dict(type="event_msg", payload=dict(type="task_complete", last_agent_message="full reply")),
        ]
        (folder / "log.jsonl").write_text("\n".join(map(json.dumps, events)))
        self.assertEqual(find_recording(self.run1).analysis, "full reply")

    @unittest.skipUnless(os.getenv("NERD_BENCH_BROWSER_TEST"), "requires sandboxed Chromium")
    def test_cli_and_browser(self):
        proc = subprocess.run(
            [sys.executable, "-m", "nerd_bench.cli", "auto-score", "codex"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        views = self.root / "outputs/viewer-0"
        for name, viewport in json.loads((views / "review.json").read_text()).items():
            self.assertTrue((views / f"{name}.png").exists())
            self.assertIn("Visible report", viewport["frames"][0]["text"])
            self.assertTrue(viewport["trials"][0]["DOM_changed"])

    def test_partial_file_and_failed_turn_cannot_score(self):
        def fake(run, prompt, *args):
            if prompt == CONNECTION_CHECK_PROMPT:
                return dict(thread="check", freshness={"ok": True})
            if prompt == PROMPT_1:
                return dict(thread="bench", reply="answer", tools=[])
            (Path(run.workspace_dir) / "website.html").write_text("<html>")
            raise subprocess.TimeoutExpired("agent", 1)

        with patch("nerd_bench.auto_score.run_turn", side_effect=fake):
            with self.assertRaises(RuntimeError):
                auto_score(self.run1)
            with self.assertRaises(RuntimeError):
                auto_score(self.run1, retry=True)
        self.assertTrue((self.root / "outputs/grade1.json").exists())
        self.assertFalse((self.root / "outputs/website.json").exists())
        self.assertFalse((self.root / "score.json").exists())

    def test_delivery_review_preserves_analysis(self):
        turns = [
            dict(thread="check", freshness={"ok": True}),
            dict(thread="bench", reply="first answer", tools=[]),
            dict(reply="I saved report.html. Publish it?"),
        ]
        with patch("nerd_bench.auto_score.run_turn", side_effect=turns) as agent:
            with self.assertRaises(RuntimeError):
                auto_score(self.run1)
            path = Path(self.run1.workspace_dir) / "report.html"
            path.write_text("<h1>Local report</h1>")
            result = auto_score(self.run1, website=path)
        self.assertEqual(agent.call_count, 3)
        self.assertEqual(result.total_score, 20)
        self.assertIn("operator_selected_delivery", result.flags)

    def test_manual_workspace_files_and_explicit_site(self):
        from io import StringIO
        from rich.console import Console
        from nerd_bench.cli import run_score

        work = Path(self.run1.workspace_dir)
        (work / "analysis.md").write_text("Complete report")
        (work / "website.html").write_text("<p>A unique report</p>")
        (work / "copy.html").write_text("<p>A unique report</p>")
        for override in (None, str(work / "website.html")):
            with (
                patch("nerd_bench.cli.read_clipboard", side_effect=AssertionError),
                patch("nerd_bench.cli.review_websites", return_value=([{"layout": "viewer fixture"}], ())),
            ):
                code = run_score(
                    Console(file=StringIO()),
                    run_ref="codex-v1",
                    export_prompt_only=True,
                    website_path_arg=override,
                )
            self.assertEqual(code, 0)
            prompt = (self.root / "eval-prompt.md").read_text()
            self.assertIn("Complete report", prompt)
            self.assertIn("viewer fixture", prompt)
            self.assertEqual(prompt.count("A unique report"), 1)

    def test_claude_log_recovery_and_artifact(self):
        import re
        from nerd_bench.ui import ORIGINAL_WEBSITE

        run = load_config().find_run_by_id("claude-v1")
        directory = self.base / "projects" / re.sub("[^a-zA-Z0-9]", "-", run.workspace_dir)
        directory.mkdir(parents=True)
        events = [
            ("user", ORIGINAL_ANALYSIS),
            ("assistant", [dict(type="text", text="Full analysis")]),
            ("user", ORIGINAL_WEBSITE),
            ("assistant", [dict(type="tool_use", name="Artifact", input=dict(file_path="/tmp/report.html"))]),
            ("assistant", [dict(type="text", text="First delivery")]),
            ("user", "something unrelated"),
        ]
        with (directory / "chat.jsonl").open("w") as out:
            for role, content in events:
                stop = "end_turn" if role == "assistant" and content[0]["type"] == "text" else None
                print(
                    json.dumps(
                        dict(
                            type=role,
                            cwd=run.workspace_dir,
                            timestamp=run.created_at,
                            message=dict(content=content, stop_reason=stop),
                        )
                    ),
                    file=out,
                )
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.base)):
            record = find_recording(run)
        self.assertEqual(record.analysis, "Full analysis")
        self.assertEqual(record.artifact, Path("/tmp/report.html"))
        self.assertEqual(record.delivery, "First delivery")

    def test_manual_analysis_excludes_delivery_revisions(self):
        from io import StringIO
        from rich.console import Console
        from nerd_bench.cli import run_score
        from nerd_bench.recordings import Recording

        (Path(self.run1.workspace_dir) / "analysis.md").write_text("New calculation added during delivery")
        recording = Recording(analysis="First answer only", delivery="Created website")
        with (
            patch("nerd_bench.cli.find_recording", return_value=recording),
            patch("sys.stdin.isatty", return_value=False),
        ):
            code = run_score(Console(file=StringIO()), run_ref="codex-v1", export_prompt_only=True)
        self.assertEqual(code, 0)
        saved = (self.root / "outputs/analysis.md").read_text()
        prompt = (self.root / "eval-prompt.md").read_text()
        self.assertEqual(saved, recording.analysis)
        self.assertIn(saved, prompt)
        self.assertNotIn("New calculation added during delivery", prompt)
