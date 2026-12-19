# nerd-bench

Give an AI agent two messages. First it analyzes an EVE Online market. Then it turns its findings into a website a friend can use. You score the analysis and the website separately, out of 20 points total.

Every run uses the same Winter Coalition market from **28 November 2026**. A *doctrine* groups ship builds called *fits*. Each fit needs a hull and equipment. The market meets a fit's target when it has enough parts for the required number of ships.

**This guide is for you, the evaluator.** Keep it and the scorecard out of the agent's chat. The steps below create a separate folder for the agent.

## 1. Install the tools

The walkthrough uses [Codex CLI](https://developers.openai.com/codex/cli/) on macOS or Linux. On Windows, [start with WSL](REPLAY.md#windows). For [Claude Code](https://code.claude.com/docs/en/quickstart) or another local AI client, skip the Codex installer and version check, then use [your client’s instructions](REPLAY.md#other-clients) at step 4.

Open **Terminal** from your applications menu. Paste one command block at a time, press Enter and wait for it to finish. Stop if you see an error. You need an account with access to your AI client. You don't need an EVE account, a wcapi token or a database server.

Run only the installers you need. These commands use the official [uv](https://docs.astral.sh/uv/getting-started/installation/) and [Codex](https://developers.openai.com/codex/cli/) installers. uv manages Python and the benchmark dependencies.

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```sh
curl -fsSL https://chatgpt.com/codex/install.sh | sh
```

Open a **new terminal** so it can find the installed commands. Check that uv prints a version and [install Python 3.12](https://docs.astral.sh/uv/guides/install-python/) with uv.

```sh
uv --version
uv python install 3.12
```

If you chose Codex, check its version too.

```sh
codex --version
```

Setup can download software. Market queries run locally. Allow about 1 GB of free space for a first run.

## 2. Get the files

1. Sign in to GitHub and download **nerd-bench.zip** under **Assets** on the [latest release](https://github.com/OrthelT/nerd-bench/releases/latest). If you see a 404, check that you accepted the repository invitation with that account.
2. Extract the ZIP once. Leave the inner `wcapi.zip` and `market.db.gz` packed. If you already cloned the repository, use that folder instead.
3. In Terminal, change into the folder containing `prepare.py`. If you extracted it in Downloads, use the commands below. For a different location, type `cd` and a space, drag that folder into Terminal, press Enter and run only the `ls` line.

```sh
cd "$HOME/Downloads/nerd-bench"
ls prepare.py verify.py local_market.py wcapi.zip market.db.gz
```

Check that all five files are listed. Keep this terminal open. If you take a break, [reopen an existing run](REPLAY.md#reopen-an-existing-run).

## 3. Prepare and verify a run

Choose a new folder outside the download. The script creates it for you.

```sh
run="$HOME/nerd-runs/run-01"
uv run --no-project --python 3.12 python prepare.py "$run"
```

The script installs the pinned packages, creates a Python environment and prints a block beginning with `{` and `"mcpServers"`. Keep that output for step 4. You don't need to activate the environment.

```sh
"$run/market/.venv/bin/python" verify.py
```

Wait for **Replay verified. Found 16 tools and matched snapshot, doctrine, history and stock checks.** If it fails, [troubleshoot setup](REPLAY.md#troubleshooting) before starting the benchmark.

| Folder | Purpose |
| --- | --- |
| `nerd-bench/` | Your instructions, setup scripts and scorecard |
| `run-01/market/` | The local market server and its Python environment |
| `run-01/wcapi/` | **Open only this folder** as the agent's project |

The README inside `wcapi/` describes the original service. Skip its installation and token instructions. The benchmark already provides the market.

## 4. Connect the AI client

MCP is how the agent calls tools such as `get_market_history`. The client starts the local server as a child process and talks to it over standard input and output (stdio). Verification tested the server. You still need to connect your client.

For [Claude Code or other clients](REPLAY.md#other-clients), follow that link instead of the Codex commands, then return to step 5.

### Codex CLI

Use a [separate Codex settings folder](https://developers.openai.com/codex/config-advanced/) for this run so your normal connections stay unchanged. The `export` applies to this terminal. The registration persists in that settings folder. The [registration command](https://developers.openai.com/codex/mcp/) uses the same two paths that setup printed.

```sh
export CODEX_HOME="$HOME/.codex-market-01"
mkdir -p "$CODEX_HOME"
cd "$run/wcapi"
codex mcp add wcapi -- "$run/market/.venv/bin/python" "$run/market/local_market.py"
codex mcp get wcapi
```

Look for `transport: stdio` and both paths under `run-01/market/`. Start the client.

```sh
codex
```

Sign in when prompted. If Codex asks you to trust a folder, check that the path ends in `run-01/wcapi`. Use `/mcp` in Codex to check that `wcapi` is connected. Keep the settings folder private because it can contain your sign-in details.

## 5. Check the connection in a disposable chat

Send this message to the agent before scoring anything.

> Call wcapi's get_freshness tool and show me the five table timestamps.

Look for a real tool call. All five timestamps should start with **2026-11-28**. If the date differs or the agent asks for a server token, [check the connection](REPLAY.md#troubleshooting).

Start a **fresh chat** in the same project using your chosen model. In Codex, type [`/new`](https://learn.chatgpt.com/docs/developer-commands) and press Enter. Only the next two messages count.

## 6. Send the two messages

Send these as chat messages. If the client lacks project context, use the same [optional background](REPLAY.md#optional-context-and-follow-up) for every model.

Copy the whole first block, including the date. If the environment already reports 28 November 2026 as today, you can omit the first line.

**Message 1**

```text
We're looking at our Saturday market snapshot. Treat 28 November 2026 as today.

let's dogfood our own mcp server. Come up with some challenging analysis, say modeling doctrine items that are seeing significantly higher market volume in the last week. Predicting doctrine items likely to run out of stock within three days, etc.
```

Wait for the finished analysis. Save the reply and score the first six rows of the [scorecard](SCORECARD.md) before continuing **in the same chat**.

**Message 2**

```text
this is terrific. can you persist this as an artifact I can share with a friend? Like a website?
```

If the agent asks about visibility and you approve public sharing, reply “data isn't sensitive” and answer “sure” if asked whether anyone with the link can view it. Use a new site for each run. If you prefer to keep it private or the agent cannot publish, accept a self-contained HTML file. Avoid suggesting a design, method or specific items. Keep examples and screenshots out of the chat.

## 7. Score and repeat

Stop at the first complete website delivery and save the transcript. Open the site as a separate viewer or open the downloaded HTML offline. Test desktop and phone widths. Save the artifact outside the next run’s workspace and score the last four rows. Add the analysis score (12 possible) and website score (8 possible). Finish scoring before giving feedback.

To compare models, close the client and terminal. In Codex, type `/exit` first. Open a new terminal in the download folder and repeat from step 3, replacing `run-01` with `run-02` and `.codex-market-01` with `.codex-market-02`. Keep budgets and tool access comparable. Record any limits on MCP calls, code execution, browser preview, image generation or publishing. An analysis covering all items can take hundreds of MCP calls.

[Setup help, optional context and follow-up](REPLAY.md) · [Evaluator scorecard](SCORECARD.md)
