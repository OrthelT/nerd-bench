import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nerd_bench.cli import build_parser
from nerd_bench.config import AgentProfile, BenchConfig, RunRecord, RunScoreSummary, TmuxSettings
from nerd_bench.tmux_cockpit import dashboard_fits, list_sessions_command


class LayoutTest(unittest.TestCase):
    def test_session_conflict_shows_the_server_and_selected_session(self):
        from io import StringIO

        from rich.console import Console
        from nerd_bench.cli import run_tmux_start

        output = StringIO()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("nerd_bench.cli.tmux_executable", return_value="tmux"),
            patch("nerd_bench.cli.load_config", return_value=BenchConfig()),
            patch("nerd_bench.cli.session_exists", return_value=True),
        ):
            status = run_tmux_start(Console(file=output, width=120), agents=["claude"],
                                    session_name="trial", detached=True)
            self.assertEqual(status, 1)
            self.assertIn("tmux -L nerd-bench list-sessions", output.getvalue())
            self.assertIn("tmux attach --session trial", output.getvalue())
            os.environ["TMUX"] = "inside"
            self.assertEqual(list_sessions_command(), "tmux list-sessions")
            os.environ["NERD_BENCH_TMUX_SOCKET"] = "custom"
            self.assertEqual(list_sessions_command(), "tmux -L custom list-sessions")

    def test_dashboard_is_selectable_and_preserves_saved_layouts(self):
        args = build_parser().parse_args(["tmux", "start", "--layout", "dashboard"])
        self.assertEqual(args.layout, "dashboard")
        self.assertEqual(TmuxSettings().layout, "dashboard")
        for layout in ("grid", "windows"):
            self.assertEqual(TmuxSettings.from_dict({"layout": layout}).layout, layout)

    def test_dashboard_reserves_agent_and_control_space(self):
        self.assertTrue(dashboard_fits(121, 40, 2))
        self.assertFalse(dashboard_fits(120, 40, 2))
        self.assertFalse(dashboard_fits(160, 39, 2))
        self.assertFalse(dashboard_fits(80, 50, 1))
        self.assertTrue(dashboard_fits(182, 50, 3))


@unittest.skipUnless(os.name == "posix", "tmux panels require Unix")
class PanelTest(unittest.TestCase):
    def test_buffer_works_without_desktop_clipboard(self):
        from nerd_bench import cockpit_ui as ui

        with patch.object(ui, "tmux") as tmux, patch("shutil.which", return_value=None):
            for prompt in ui.PROMPTS:
                self.assertIn("Ctrl+b ]", ui.copy_prompt(prompt))
                tmux.assert_called_with("set-buffer", "-w", prompt)

    def test_score_refresh_and_details(self):
        from nerd_bench import cockpit_ui as ui

        with TemporaryDirectory() as root:
            run = RunRecord(1, "test-v1", "test", "Test", "generic", root, root, root, "")
            ready = RunRecord(2, "test-v2", "test", "Test", "generic", root, root, root, "")
            run.launched_at = "2026-12-19"
            run.model_tested = "test-model"
            cfg = BenchConfig(
                agents={"test": AgentProfile("test", "Test", "generic", runs=[ready, run])}
            )
            with patch.object(ui, "load_config", return_value=cfg):
                self.assertEqual(ui.history()[0].run_id, "test-v1")
                self.assertIn("launched", ui.score_line(ui.history()[0], 53))
                run.score = RunScoreSummary(10, 6, 16, "fixture")
                (Path(root) / "SCORECARD-RESULT.md").write_text("Sample rationale")
                for width in (39, 53, 100):
                    line = ui.score_line(ui.history()[0], width)
                    self.assertIn("16/20", line)
                    self.assertIn("test-model", line)
                self.assertIn("10/12", ui.score_line(run, 100))
                self.assertIn("Sample rationale", ui.details(run))
