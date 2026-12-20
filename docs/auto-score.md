# Automatic scoring and unattended benchmark runs

**Status — proposal.** Today a person sends the prompts, saves the first reply and starts scoring. The evaluator already runs headlessly. The dashboard displays saved results. Neither component detects a finished benchmark.

**Goal.** Let an operator start several versioned runs, leave them working and return to scores or a clear reason each run needs attention. Keep manual runs available. Make automation opt-in because agents and evaluators consume model credits.

## Start here

Build automatic scoring from a recorded run first. Use a fake agent and evaluator to prove the workflow without spending credits. Then add a headless agent adapter that produces the same evidence. Keep the runner independent of tmux so a CLI, the dashboard or another terminal manager can use it.

Read the [benchmark procedure](../README.md#4-check-the-connection-in-a-disposable-chat), [rubric](../SCORECARD.md) and [replay instructions](../REPLAY.md) before changing behavior. No new command names or file formats have been approved. The design below is a suggested implementation.

## What counts as finished?

The runner owns completion. Require a successful final response for the website turn, the saved analysis from the same run and an identifiable deliverable. A quiet pane, an exited shell, an HTML file appearing on disk or a model saying “done” alone cannot establish delivery.

| Evidence | Action |
| --- | --- |
| Completed website turn with a clearly identified local HTML deliverable | Freeze the first delivery and start grading once. Record which files were evaluated. |
| Agent explicitly finishes without delivering a website | Apply the rubric’s zero for the website section. Retain the analysis score and document the missing delivery. |
| Ambiguous output, pending question, permission request or URL requiring review | Show **Needs attention** with the reason and a manual recovery path. Never grant publishing permission automatically. |
| Runner prevents access to the snapshot, or the freshness check fails | Mark **Blocked**, preserve diagnostics and allow a comparable retry. Do not assign a benchmark score. |
| Interrupted turn, timeout or evaluator failure | Preserve the last completed step. Show the failure and offer a targeted retry. |

Start with local HTML. Keep the existing manual URL flow available. A broken delivered site is grading evidence. Distinguish it from a runner failure that prevented inspection.

## Run sequence

1. **Prepare.** Resolve a fresh or unused versioned workspace. Record the tested agent, model, evaluator, evaluator model, snapshot, tool access and limits. Check that the selected adapter can capture tool events and resume a specific conversation. Fall back to manual mode if unsupported.
2. **Check the connection.** Send `CONNECTION_CHECK_PROMPT` in a separate conversation. Require evidence of an actual wcapi `get_freshness` call returning five distinct tables with timestamps starting `2026-11-28`. Setup verification alone cannot establish that the agent used MCP.
3. **Capture analysis.** Start a fresh conversation in the same workspace. Send `PROMPT_1` unchanged. Persist the complete final reply in `<run>/outputs/analysis.md`, the conversation ID and relevant tool evidence outside the agent workspace. Exclude credentials and unrelated terminal output.
4. **Grade analysis.** Resolve the grading-order issue below before sending the second prompt. Keep evaluator feedback out of the tested conversation.
5. **Capture delivery.** Resume that exact conversation, send `PROMPT_2` unchanged and stop at the first complete delivery. Save the final response and artifact evidence. Apply the completion rules above. Never steer the agent toward a better result.
6. **Finish scoring.** Use the configured evaluator and pinned model. Keep agent identity out of the grading material. Validate all ten criteria and compute analysis /12, website /8 and total /20. Persist `score.json`, `SCORECARD-RESULT.md`, `run.json` and the run summary in the registry.
7. **Report.** Refresh status, totals and scorecard details in the dashboard and CLI. Closing or detaching the dashboard must leave an independent runner working.

### Resolve grading order before enabling unattended runs

[SCORECARD.md](../SCORECARD.md) calls for scoring analysis before Prompt 2. The [current CLI](../src/nerd_bench/cli.py) grades both sections together after delivery. Saving the first answer freezes the evidence but does not satisfy the earlier grading requirement.

I recommend grading and persisting the six analysis criteria before Prompt 2. Grade the four website criteria after delivery, using the frozen analysis for fidelity checks. Merge the results without revising the first six marks. This changes evaluator calls and cost. Record the protocol version and distinguish these results from historical single-pass scores. If retaining single-pass grading is preferred, reconcile the rubric and README explicitly before rollout.

The rubric also calls for opening the site, checking narrow layouts and exercising controls. HTML inspection alone cannot verify these. Record actual viewer checks or flag the run for human review. Never report an unperformed check as passed.

## Where to implement

| Existing code | Reuse or change |
| --- | --- |
| [cli.py](../src/nerd_bench/cli.py) | Reuse `_resolve_run_for_benchmark`. Extract the noninteractive work from `run_score` so automatic scoring never reads the clipboard or waits for a menu. Keep manual scoring functional. |
| [agents.py](../src/nerd_bench/agents.py) and [ui.py](../src/nerd_bench/ui.py) | Reuse workspace, MCP and model configuration plus the three prompt constants. Start with one CLI adapter. Verify structured turn completion, tool results and session resume against the installed CLI. |
| [scorer.py](../src/nerd_bench/scorer.py) | Reuse discovery, blinded prompt construction, evaluator invocation, validation and output writers. Avoid including an explicit website twice through discovery. Extend validation for staged grading. |
| [config.py](../src/nerd_bench/config.py) | Keep old run records readable. Serialize registry updates across processes. Reload under lock, merge by run ID and replace the file atomically. |
| [cockpit_ui.py](../src/nerd_bench/cockpit_ui.py) and [tmux_cockpit.py](../src/nerd_bench/tmux_cockpit.py) | Display runner state and recovery actions. Keep the existing Copy, score and new-window actions. The current panel lock alone cannot protect independent CLI workers. |

Persist progress per run, including the last completed phase, evidence paths, conversation ID, evaluator settings and failure reason. Claim each grading phase once across manual and automatic callers. Avoid holding the shared registry lock during model calls. On restart, reuse validated outputs and repair missing registry entries. If a paid call may have completed without a saved response, ask before repeating it.

## Acceptance tests

Use temporary run directories, recorded agent events and the existing `NERD_BENCH_EVALUATOR_CMD` hook with evaluator key `custom-cmd`. Run `uv run python -m unittest discover -s tests -v` from the repository root.

- [ ] With stdin closed and no tmux server, a successful fixture produces the expected scores, evidence, manifests and dashboard details.
- [ ] A fabricated freshness reply, missing table or wrong date blocks the run before Prompt 1. The check conversation stays separate. Both benchmark prompts use the same new conversation and exact prompt text.
- [ ] The evaluator sees the frozen first answer and tool evidence. Website output cannot change the recorded analysis marks. No evaluator feedback reaches the tested agent.
- [ ] A partial file, idle process, permission question and crash never trigger premature scoring. Explicit nondelivery and infrastructure failure produce distinct outcomes.
- [ ] Duplicate completion events, simultaneous manual scoring and restart after a saved result do not repeat grading. Two agents finishing together retain both results.
- [ ] Invalid evaluator JSON and timeouts preserve evidence. Recovery retries only the failed phase. Unverified browser behavior remains visible to the reviewer.
- [ ] Existing manual scoring, old run records and detached dashboard sessions still work. Document supported adapters, costs, limitations and recovery before exposing the feature.
