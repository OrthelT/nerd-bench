# Setup help

[Return to the walkthrough](README.md)

## Windows

Use a Linux terminal in [Windows Subsystem for Linux (WSL)](https://learn.microsoft.com/en-us/windows/wsl/install). The pinned database library, pyturso 0.8.1, includes prebuilt packages for Linux and macOS. Native Windows may require a source build.

1. If you don't have WSL, open PowerShell as administrator, run `wsl --install`, restart Windows and open **Ubuntu**. Choose a Linux username and password if prompted.
2. Run [step 1](README.md#1-install-the-tools) inside Ubuntu. Use an AI client installed in the same Linux environment. If `curl` is missing, run `sudo apt update && sudo apt install curl`.
3. Download **nerd-bench.zip** from the [release assets](https://github.com/OrthelT/nerd-bench/releases/latest) and extract it in Windows. In Ubuntu, run `cd ~` and then `explorer.exe .`. Copy the `nerd-bench` folder that directly contains `prepare.py` into the Explorer window that opens.
4. In Ubuntu, use the following commands for the folder check, then [continue with step 3](README.md#3-prepare-and-verify-a-run).

```sh
cd "$HOME/nerd-bench"
ls prepare.py verify.py local_market.py wcapi.zip market.db.gz
```

## Other clients

Use a client that can launch a local stdio process on the machine where you ran setup. A client that only accepts a remote server URL cannot launch this package directly.

### Save the client configuration

This block recreates the JSON printed by setup and saves it to `market/wcapi.json`. You can also use it if you lost the original output. Paste the entire block into the terminal from step 3, including the final `PY` line. If you reopened Terminal, first set `run="$HOME/nerd-runs/run-01"` with your run number.

```sh
"$run/market/.venv/bin/python" - "$run/market" <<'PY'
import json, sys
from pathlib import Path
folder = Path(sys.argv[1])
server = {"command": sys.executable, "args": [str(folder / "local_market.py")]}
config = json.dumps({"mcpServers": {"wcapi": server}}, indent=2)
(folder / "wcapi.json").write_text(config)
print(config)
PY
```

### Claude Code

Install and sign in to [Claude Code](https://code.claude.com/docs/en/quickstart).

In the same terminal as step 3, run the following commands. The [strict configuration flag](https://code.claude.com/docs/en/cli-reference) loads the specified MCP server for this session and skips your other MCP configurations.

```sh
cd "$run/wcapi"
claude --strict-mcp-config --mcp-config "$run/market/wcapi.json"
```

After the [step 5 connection test](README.md#5-check-the-connection-in-a-disposable-chat), exit Claude Code with Ctrl+C and repeat the same two commands to start the scored chat with the same server.

### A graphical client

In the client's MCP settings, add a local server. If it accepts a JSON file in the `mcpServers` format, import `wcapi.json` from the previous step. Otherwise, enter the following values.

| Field | Value |
| --- | --- |
| Name | `wcapi` |
| Transport | Local or stdio |
| Command | Copy the absolute path ending in `market/.venv/bin/python` from `command`. |
| Arguments | Add a single argument. Copy the absolute path ending in `market/local_market.py` from `args`. |
| URL, token, environment variables | Leave blank. |

Use a separate profile if you already have a wcapi connection. Restart the client if needed and open only `run-01/wcapi/` as the project.

[Check the connection](README.md#5-check-the-connection-in-a-disposable-chat) in a throwaway chat and start a new one for the two messages.

## Reopen an existing run

You can restart the client without reinstalling packages or rerunning `prepare.py`. Use the original run number in both paths. For Codex, restore the settings folder as well as the project folder.

```sh
run="$HOME/nerd-runs/run-01"
export CODEX_HOME="$HOME/.codex-market-01"
cd "$run/wcapi"
codex mcp get wcapi
```

If Codex cannot find the entry, [register it in step 4](README.md#4-connect-the-ai-client). Otherwise run `codex` and repeat the connection check before starting a new attempt. To continue a conversation already in progress, use `codex resume` and select the original conversation so the agent keeps the first answer.

For Claude Code, set `run` as above and repeat the [Claude Code commands](#claude-code). To continue between messages, add `--resume` before `--strict-mcp-config` and select the conversation with the first answer.

For graphical clients, reopen the same project with the same settings. Use a new run number for a separate score.

## Troubleshooting

| Symptom | Next step |
| --- | --- |
| `uv` or `codex` is missing | Reopen Terminal after installation. Follow the installer's PATH instructions, then repeat the version check. |
| `prepare.py` cannot be found | Run `pwd` and `ls`. Change into the folder that directly contains `prepare.py`. Some ZIP tools add a second folder. |
| Missing or changed input | Extract a clean copy of the release. Leave the inner archives intact. |
| Choose a new directory | The destination already exists or is inside the repository. Pick an unused run number and repeat step 3. An interrupted installation can leave a partial folder. |
| Packages fail to install | Check internet access, available space and Python 3.12. On Windows, use WSL. Retry in a fresh directory. |
| `No module named mcp` | Verify with the Python executable inside `market/.venv` as shown in step 3. |
| `$run` is empty after reopening Terminal | [Restore the run and client settings](#reopen-an-existing-run). Run `verify.py` from the original download folder. |
| The server appears to hang | The client launches `local_market.py` and sends requests over stdio. If you started it by hand, press Ctrl+C and follow step 4. |
| Verification passes but the client has no tools, asks for a token or returns the wrong date | Check the client uses the two absolute paths from this run. Check for duplicate wcapi entries, a different client profile or a stale session. Restart from the participant folder and repeat step 5. |

## What runs locally

The participant gets an extracted copy of [wcapi at c35b815](https://github.com/OrthelT/wcapi/tree/c35b81534e00581df2ca6bef5b9ef05ca325e1d3). The server imports its own copy from `wcapi.zip`. Editing participant files cannot change the code in that archive.

`local_market.py` unpacks `market.db.gz` into a temporary directory at startup and runs the original 16 read-only market and doctrine tools. Each server process needs about 300 MB of temporary space. The extract includes the ten mapped tables, only the columns used by wcapi, and five update timestamps. The replay does not exercise hosted authentication or network performance.

Opening the participant folder keeps evaluator material out of normal project context. For a controlled comparison, use the client's file access controls to limit the agent to that folder. Keep the downloaded kit, server directory, previous answers and scorecard outside its accessible workspace.

## Optional context and follow-up

If your client lacks project context, include the same background in the first message for all models.

> We're working in wcapi, our read-only EVE Online market and doctrine service for Winter Coalition. We've used its MCP server to look at weekly sales of doctrine ships before. I prefer concise, plain explanations.

After scoring, pick one unclear term in the website. Ask what it means, then ask for a clearer label. Record whether the agent explains it correctly, updates the existing artifact and preserves the numbers. Keep this separate from the two-turn score.
