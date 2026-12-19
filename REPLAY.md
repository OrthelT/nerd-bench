# Setup options

## Windows

From the full package, run these commands in PowerShell with Python 3.12 and uv installed.

```powershell
py -3.12 prepare.py ..\run-01
..\run-01\market\.venv\Scripts\python.exe verify.py
```

Use the printed command and arguments in your MCP client. Open only `..\run-01\wcapi` for the agent.

## Live market

Use this option if you already have access to the hosted wcapi MCP service and want current market conditions. The lightweight download includes everything needed for this option.

```sh
python3 prepare.py --live ../live-01
```

Connect the existing wcapi MCP server with MARKETS and DOCTRINES permissions. Keep authentication in the client. Open only `../live-01/wcapi/` in a fresh session and use the two [messages](README.md#send-these-messages-separately). Omit the November date instruction. Record the run time and source timestamps, as market conditions change. Grade against the data available during that run.

## Local replay

The full package includes the following inputs.

- `wcapi.zip` contains the tracked [wcapi source at c35b815](https://github.com/OrthelT/wcapi/tree/c35b81534e00581df2ca6bef5b9ef05ca325e1d3) with the README, tests and dependency lockfile. The agent works in an extracted copy. The server imports the pinned archive independently.
- `market.db.gz` contains a Winter Coalition market snapshot from Saturday, 28 November 2026. It includes only the ten tables and columns mapped by wcapi. The update log covers the five tables served by the freshness tool. No previous model answers are included.
- `local_market.py` runs the original wcapi tool implementations over stdio. It gives the local process read access to markets and doctrines, with no hosted connection. It unpacks a temporary copy of the database on each launch. This tests the tools and their use by a model. HTTP authentication and network performance are outside the task.

Dependency installation can require internet access. Allow at least 300 MB of temporary space per running server, plus space for the Python environment. The launcher does not update your MCP settings. If your client uses a different configuration format, copy the printed executable path and argument into its local server settings. Do not paste the example prompts into its system instructions.

If setup is interrupted, choose a fresh destination. To check another run, use that run's `market` interpreter with `verify.py`. If the server returns today's live market instead of the snapshot, disconnect the hosted wcapi entry and restart the session.
