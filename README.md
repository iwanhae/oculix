# Oculix

Vision-driven desktop and browser automation agent for **MCP** (OpenCode, Claude Code, etc.) and **E2E testing**, powered by [`xfce-novnc`](https://git.iwanhae.kr/wan/xfce-novnc).

The current behavior and the contract with that image are specified in [docs/SPEC.md](docs/SPEC.md).

## How it works

- **Inside the container (`xfce-novnc`):** Captures the X11 root window (`DISPLAY=:1`) directly via `libX11` `XGetImage` and executes mouse/keyboard actions via `xdotool`.
- **Resilience:** Transient VLM failures (network faults, 408/409/429/5xx, malformed action JSON) are retried up to 3 times with exponential backoff. A run that still fails reports the cause in its result (`error`, `vlm_retry_log`) instead of raising an opaque exception.
- **Human observation (`noVNC`):** Port `6080` stays open so a human can watch or intervene live at `http://localhost:6080/vnc.html`.
- **Entry points:**
  - `oculix mcp`: MCP stdio server (`MCPServer`) exposing `run_task`, `desktop_screenshot`, `desktop_action`, `get_live_view_url`, and `reset_desktop`.
  - `oculix test <spec.yaml ...>`: YAML E2E spec runner producing `result.json` and a self-contained `report.html` with step-by-step screenshots.
  - `oculix run "<goal>"`: Single autonomous task from the CLI.

## Setup

```bash
uv sync --python 3.12 --extra dev
```

Set one VLM API key (auto-detected, or override with `OCULIX_PROVIDER` / `OCULIX_MODEL`):

```bash
export GEMINI_API_KEY=...         # default model: gemini-2.5-flash
# or export OPENAI_API_KEY=...    # default model: gpt-4o-mini
# or export ANTHROPIC_API_KEY=... # default model: claude-sonnet-4-20250514
# or export OPENROUTER_API_KEY=... # default model: google/gemini-2.5-flash
```

Optional (OpenRouter provider only): `OCULIX_REASONING` is sent as the API `reasoning` object. Use a shorthand effort level (`none`, `low`, `high`, ...) or a JSON object (e.g. `'{"enabled": false}'`).

```bash
export OCULIX_REASONING=none   # disable reasoning tokens
```

## Quickstart

```bash
# Start container and take a screenshot
uv run oculix up
uv run oculix screenshot --out shot.png

# Run a single autonomous task
uv run oculix run "Search for xfce4-terminal and verify results appear" --url https://duckduckgo.com

# Run E2E YAML specs
uv run oculix test examples/duckduckgo-search.yaml

# Stop container
uv run oculix down
```

## OpenCode MCP configuration

```json
{
  "mcp": {
    "oculix": {
      "type": "local",
      "command": ["uv", "--directory", "/Users/wan/git/oculix", "run", "oculix", "mcp"],
      "environment": {
        "GEMINI_API_KEY": "{env:GEMINI_API_KEY}",
        "OCULIX_IMAGE": "xfce-novnc:latest",
        "OCULIX_RESOLUTION": "1280x800"
      }
    }
  }
}
```
