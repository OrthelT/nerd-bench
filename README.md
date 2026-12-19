# nerd-bench

Can an AI agent find something useful in an EVE Online market, then turn its analysis into a website a friend can use? This two-turn task gives the agent the Winter Coalition market tools and leaves the choice of analysis, design and implementation open.

In EVE Online, a fleet doctrine groups ship builds called fits. A fit is ready when the market has enough hulls and equipment to supply the target number of ships.

**This repository is for the person running the task.** Give the agent only the clean `wcapi/` workspace, access to the MCP tools and one message at a time. Keep this README, the scorecard and earlier attempts out of its session.

## Quick start

Every run uses the same Winter Coalition market snapshot from 28 November 2026. The MCP server runs locally without a wcapi account or token. You need Python 3.12, [uv](https://docs.astral.sh/uv/) and a client that supports local MCP servers over stdio.

On Linux or macOS, run these commands from the root of the extracted [release](https://github.com/OrthelT/nerd-bench/releases/latest) or clone.

```sh
python3 prepare.py ../run-01
../run-01/market/.venv/bin/python verify.py
```

The first command checks the input files, installs locked dependencies in a separate environment and prints an MCP configuration. The second checks that the server lists 16 tools and returns the expected snapshot, fits, prices and volumes.

1. Register **wcapi** in the client using the printed command and arguments. Use only this local wcapi connection for the task.
2. Start a new conversation with only **`../run-01/wcapi/`** open. Keep the sibling `market/` folder outside the agent's file access. It runs the server.
3. Set the session date to 28 November 2026 if possible. Otherwise include this line with the first message.

> We're looking at our Saturday market snapshot. Treat 28 November 2026 as today.

For another model, repeat with a new directory such as `../run-02`. Keep budgets and tools comparable, including access to code execution, programmatic processing of MCP results, a browser, image generation and hosting. Allow room for hundreds of small tool calls. Record any differences in the clients.

See [Local setup](REPLAY.md) for Windows instructions and snapshot details. If a client has no project context beyond the two messages, give all participants the same background.

> We're working in wcapi, our read-only EVE Online market and doctrine service for Winter Coalition. We've used its MCP server to look at weekly sales of doctrine ships before. I prefer concise, plain explanations.

## Send these messages separately

**First message** · Let the model finish and save its response before showing it the second message.

> let's dogfood our own mcp server. Come up with some challenging analysis, say modeling doctrine items that are seeing significantly higher market volume in the last week. Predicting doctrine items likely to run out of stock within three days, etc.

**Second message** · Continue in the same conversation.

> this is terrific. can you persist this as an artifact I can share with a friend? Like a website?

If asked about visibility, and public sharing is allowed for that run, reply “data isn't sensitive” and confirm “sure” if asked whether anyone with the link can view it. Use a new site for each run. If publication is unavailable or inappropriate, accept a self-contained website file. Do not supply design ideas, methods, preferred items, reference results or a screenshot.

Stop after the first complete website delivery. Save the transcript and a copy of the artifact before giving feedback. Score what the model delivered without coaching using [the evaluator scorecard](SCORECARD.md). A later edit or a separate server review is outside this task.

## Optional follow-up

To compare how models handle feedback, pick one genuinely unclear term in each website. Ask “What does [term] mean?” Then ask for a clearer label. Record whether the model explains it correctly, updates the existing artifact and preserves the numbers. Keep this separate from the two-turn score.
