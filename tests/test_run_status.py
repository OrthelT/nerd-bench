import unittest
from io import StringIO
from unittest.mock import patch

from rich.console import Console

from nerd_bench.cli import run_status
from nerd_bench.config import AgentProfile, BenchConfig, RunRecord, RunScoreSummary


class RunStatusTest(unittest.TestCase):
    def test_scorer_widths(self):
        agent = AgentProfile("claude", "Claude Code", "claude")
        run = RunRecord(1, "claude-v1", "claude", "Claude Code", "claude", ".", ".", ".", ".")
        run.model_tested = "claude-opus-4-6-20261219"
        run.score = RunScoreSummary(8, 9, 17, "codex")
        agent.add_run(run)
        cfg = BenchConfig(runs_dir=".", agents={"claude": agent})
        for width in (39, 49, 58, 59, 80, 94, 95, 129, 130):
            with (
                self.subTest(width=width),
                patch("nerd_bench.cli.load_config", return_value=cfg),
                patch("nerd_bench.cli.detect_installed_agents", return_value=[]),
            ):
                output = StringIO()
                run_status(Console(file=output, width=width))
                history = output.getvalue().split("Versioned benchmark runs")[1]
                for value in ("claude-v1", "claude-opus-4-6-20261219", "scored", "17/20"):
                    self.assertIn(value, history)
                self.assertEqual("Status" in history, width >= 59)
                self.assertEqual("Updated" in history, width >= 95)
                self.assertEqual("Folder" in history, width >= 130)
