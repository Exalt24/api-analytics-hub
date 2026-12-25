# OpenClaw help desk turn

One OpenClaw agent turn over the HaloPSA, Hudu and Yeastar clients in `app/msp/`, run locally against the stand-in servers with invented records.

| File | What it is |
| --- | --- |
| `openclaw.json` | the model provider (key read from `GROQ_API_KEY`), the MCP server `msp` and the only tools the agent may use: `read` and the two msp tools |
| `workspace/skills/msp-desk/SKILL.md` | the custom skill: how to triage open tickets |
| `morning-triage.md` | the message sent |

The MCP server is `python -m app.msp.mcp_server --standins`. It offers `open_tickets` and `set_ticket_priority` over stdio, starts the three stand-ins on 127.0.0.1 inside its own process and writes the requests they received to `msp-standin-requests.log`.

## Run it

Needs Node 24.16 or newer on the 24 line (or 26.1 or newer), the repository's Python environment (`pip install -r requirements.txt`) and a Groq API key. Install OpenClaw outside the repository and give it a throwaway home, so its config and state stay out of yours. On Windows it still wrote SQLite runtime files to `%LOCALAPPDATA%\openclaw`; delete that folder afterwards if you did not already have one. The saved run was made on Windows from PowerShell; the same steps in shell form:

```bash
export MSP_REPO="$PWD"                                    # the repository root
export MSP_PYTHON="$MSP_REPO/.venv/Scripts/python.exe"    # macOS or Linux: .venv/bin/python
export GROQ_API_KEY=...                                   # never put it in openclaw.json

scratch="$(mktemp -d)"
mkdir "$scratch/home" "$scratch/state"
export OPENCLAW_HOME="$scratch/home" OPENCLAW_STATE_DIR="$scratch/state"
npm install --prefix "$scratch" openclaw@2026.12.20

node "$scratch/node_modules/openclaw/openclaw.mjs" agent exec \
  --config "$MSP_REPO/openclaw/openclaw.json" --cwd "$MSP_REPO/openclaw/workspace" \
  --state-dir "$OPENCLAW_STATE_DIR" --message-file "$MSP_REPO/openclaw/morning-triage.md" --json

cat msp-standin-requests.log                              # ends with the POST that changed the priority
rm -rf "$scratch"
```

`agent exec` runs one turn without a Gateway, so it installs no service and connects no messaging channel. Name the skill in the message with `$msp-desk`: a run that only said "use the skill" did not open it.

The run of 2026-12-25 (tool calls, answer and the stand-ins' request log) is in [docs/test-runs/2026-12-25-openclaw-msp-turn.txt](../docs/test-runs/2026-12-25-openclaw-msp-turn.txt).

## Real instances

Without `--standins` the server reads `HALOPSA_URL`, `HALOPSA_CLIENT_ID`, `HALOPSA_CLIENT_SECRET`, `HALOPSA_TENANT` (hosted HaloPSA), `HUDU_URL`, `HUDU_API_KEY`, `YEASTAR_URL`, `YEASTAR_CLIENT_ID` and `YEASTAR_CLIENT_SECRET`. That path has not been run against a vendor account.
