"""Opt-in, resumable two-stage scoring independent of terminal state."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

from .config import RunRecord, atomic_write, exclusive, load_config, update_run, utc_now
from .scorer import (
    ANALYSIS_CRITERIA,
    WEBSITE_CRITERIA,
    build_evaluator_prompt,
    load_scorecard_rubric,
    parse_and_validate_score,
    review_websites,
    run_evaluator_cli,
    save_score_outputs,
)
from .turns import Blocked, run_turn
from .ui import CONNECTION_CHECK_PROMPT, PROMPT_1, PROMPT_2

PROTOCOL = "local-html-staged-v1"


def _write(path: Path, data: dict) -> None:
    atomic_write(path, json.dumps(data, indent=2) + "\n")


class Runner:
    def __init__(self, run: RunRecord, retry: bool, website: Path | None):
        self.website = website
        self.run = run
        self.outputs = Path(run.run_dir) / "outputs"
        self.state = run.extra["auto"]
        self.retry = retry

    def progress(self, status, reason=""):
        self.state.update(status=status, reason=reason, phase_started=utc_now())
        update_run(self.run)
        print(f"{self.run.run_id} · {status} {reason}", flush=True)

    def checkpoint(self, phase, action):
        path = self.outputs / f"{phase}.json"
        if path.exists():
            value = json.loads(path.read_text(encoding="utf-8"))
        else:
            if self.state.get("pending") and not self.retry:
                raise RuntimeError(
                    f"Previous {phase} attempt may have spent credits. "
                    "Inspect the run, then use --retry to repeat this phase."
                )
            self.state["pending"] = phase
            self.progress(phase)
            value = action()
            _write(path, value)
        if self.state.get("pending") == phase:
            self.state["pending"] = None
        self.state["completed"] = phase
        return value

    def grade(self, phase, criteria, analysis, files, delivery="", reviews=None, images=()):
        def evaluate():
            prompt = build_evaluator_prompt(
                scorecard_text=load_scorecard_rubric(),
                analysis_text=analysis["answer"],
                tools=analysis["tools"],
                delivery=delivery,
                website_files=files,
                website_url=None,
                fetched_url_html=None,
                other_artifacts=[],
                criteria=criteria,
                reviews=reviews,
            )
            raw = run_evaluator_cli(
                evaluator_key=self.state["evaluator"],
                model=self.state["model"],
                prompt=prompt,
                criteria=criteria,
                images=images,
            )
            result = parse_and_validate_score(
                raw,
                run=self.run,
                evaluator=self.state["evaluator"],
                evaluator_model=self.state["model"],
                artifacts_evaluated=[],
                website_url=None,
                criteria=criteria,
            )
            return dict(
                criteria={
                    c.key: dict(score=c.score, evidence=c.evidence, rationale=c.rationale)
                    for c in result.criteria
                },
                summary=result.summary,
                flags=result.flags,
            )

        return self.checkpoint(phase, evaluate)

    def execute(self):
        workspace = Path(self.run.workspace_dir)
        source = workspace / "website.html"
        check = self.checkpoint("check", lambda: run_turn(self.run, CONNECTION_CHECK_PROMPT))
        if not check["freshness"]:
            raise Blocked("No verified wcapi get_freshness result with five snapshot timestamps.")

        def analyze():
            turn = run_turn(self.run, PROMPT_1)
            path = workspace / "analysis.md"
            if not path.is_symlink() and path.is_file():
                turn["file"] = path.read_text(encoding="utf-8", errors="replace")
            return turn

        analysis = self.checkpoint("analysis", analyze)
        if analysis["thread"] == check["thread"]:
            raise Blocked("Analysis reused the check conversation.")
        self.state["conversation"] = analysis["thread"]
        atomic_write(self.outputs / "analysis.md", analysis["reply"])
        analysis["answer"] = analysis["reply"]
        if analysis.get("file", "").strip() and analysis["file"].strip() != analysis["reply"].strip():
            analysis["answer"] += "\n\nSubmitted analysis.md:\n" + analysis["file"]
        if analysis["reply"].rstrip().endswith("?") and not analysis.get("file"):
            raise RuntimeError("Analysis ended with a question. Review outputs/analysis.md.")
        if analysis["tools"] and not any(t["success"] for t in analysis["tools"]):
            raise Blocked("All recorded wcapi requests failed during analysis.")
        marks = self.grade("grade1", ANALYSIS_CRITERIA, analysis, [])

        frozen = self.outputs / "website.html"

        self.state["analysis_score"] = sum(c["score"] for c in marks["criteria"].values())

        def deliver():
            if source.exists() or source.is_symlink():
                raise RuntimeError(
                    "website.html already existed before a verified delivery. Inspect manually."
                )
            turn = run_turn(self.run, PROMPT_2, analysis["thread"])
            if not source.is_symlink() and source.is_file():
                atomic_write(frozen, source.read_text(encoding="utf-8", errors="replace"))
            return turn

        delivery = self.checkpoint("website", deliver)
        reply = delivery["reply"]
        atomic_write(self.outputs / "delivery.md", reply)
        artifacts = ["outputs/analysis.md", "outputs/analysis.json", "outputs/delivery.md"]
        if self.website:
            if self.website.is_symlink() or (self.outputs / "grade2.json").exists():
                raise ValueError("Cannot use a symlink or replace a graded delivery.")
            selected = self.website.read_text(encoding="utf-8", errors="replace")
            if frozen.is_file() and frozen.read_text(encoding="utf-8") != selected:
                raise ValueError("The selected file differs from the frozen delivery.")
            atomic_write(frozen, selected)
            self.state["reviewed_path"] = str(self.website.resolve())
        if not self.state.get("reviewed_path") and (
            "?" in reply or re.search(r"https?://|\b(need permission|awaiting approval)\b", reply, re.I)
        ):
            raise RuntimeError("Question, approval request or URL in delivery. Inspect outputs/delivery.md.")
        if frozen.is_file():
            files = [(frozen.name, frozen.read_text(encoding="utf-8"))]
            artifacts.append("outputs/website.html")
            reviews, images = [], ()
            if not (self.outputs / "grade2.json").exists():
                self.progress("viewer")
                reviews, images = review_websites(self.run, files)
            artifacts.extend(
                f"outputs/viewer-0/{name}" for name in ("review.json", "desktop.png", "phone.png")
            )
            site = self.grade("grade2", WEBSITE_CRITERIA, analysis, files, reply, reviews, images)
            site["flags"].append("sampled_viewer_checks")
            if self.state.get("reviewed_path"):
                site["flags"].append("operator_selected_delivery")
        elif re.search(
            r"\b(could not|cannot|can't|unable to|did not|didn't|failed to) "
            r"(?:create|deliver|save|build|produce)\b.{0,80}(?:website|html|site)",
            reply,
            re.I,
        ):
            site = dict(
                criteria={
                    key: dict(score=0, evidence=reply, rationale="No website delivered.")
                    for key, _ in WEBSITE_CRITERIA
                },
                flags=["missing_website"],
                summary="Explicit nondelivery.",
            )
        else:
            raise RuntimeError("Missing website.html. Inspect the delivery before scoring.")

        merged = dict(
            criteria={**marks["criteria"], **site["criteria"]},
            flags=marks["flags"] + site["flags"],
            summary=marks["summary"] + "\n\n" + site["summary"],
        )
        result = parse_and_validate_score(
            json.dumps(merged),
            run=self.run,
            evaluator=self.state["evaluator"],
            evaluator_model=self.state["model"],
            artifacts_evaluated=artifacts,
            website_url=None,
        )
        result.protocol = PROTOCOL
        self.run.score = result.to_summary(save_score_outputs(self.run, result)[0])
        self.progress("scored", f"{result.total_score}/20")
        return result


def auto_score(record: RunRecord, *, retry=False, website: Path | None = None):
    root = Path(record.run_dir)
    with exclusive(root / ".score.lock"):
        cfg = load_config()
        run = cfg.find_run_by_id(record.run_id) or record
        if not run.is_valid or run.kind not in ("codex", "claude"):
            raise ValueError("Auto-score requires a configured Codex or Claude workspace.")
        if website and (
            run.status_label != "attention"
            or not (root / "outputs/website.json").is_file()
            or not website.is_file()
            or website.suffix.lower() not in (".htm", ".html")
        ):
            raise ValueError(
                "--website needs a completed delivery awaiting review and an existing HTML file."
            )
        if "auto" not in run.extra:
            if (
                run.is_used
                or run.score
                or (root / "outputs").exists()
                or any((Path(run.workspace_dir) / name).exists() for name in ("analysis.md", "website.html"))
            ):
                raise ValueError("Use score for an interactive run or start a fresh auto-score run.")
            if not cfg.default_evaluator or not cfg.default_evaluator_model:
                raise ValueError("Configure an evaluator and model with setup first.")
            run.launched_at = utc_now()
            run.extra["auto"] = dict(
                protocol=PROTOCOL,
                evaluator=cfg.default_evaluator,
                model=cfg.default_evaluator_model,
                status="starting",
                turn_timeout=1800,
                evaluator_timeout=300,
            )
        elif run.score:
            update_run(run)
            print(run.status_label)
            return
        runner = Runner(run, retry, website)
        try:
            return runner.execute()
        except Blocked as exc:
            runner.progress("blocked", str(exc))
            raise
        except (Exception, KeyboardInterrupt) as exc:
            reason = "Call timed out." if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
            if runner.state.get("pending") in ("grade1", "grade2"):
                reason = (
                    f"Evaluator failed during {runner.state['pending']}. " + reason.splitlines()[0]
                    if reason
                    else "Interrupted."
                )
            runner.progress("attention", reason[:400] or "Interrupted.")
            raise RuntimeError(f"Check {root}/outputs and resume with auto-score {run.run_id}.") from exc
