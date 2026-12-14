"""MCP server exposing Oculix desktop/browser automation tools."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer

from oculix.actions import Action, ActionType
from oculix.agent import AgentLoop
from oculix.desktop import DockerDesktop
from oculix.vlm import create_vlm_client, describe_error


def build_desktop_from_env() -> DockerDesktop:
    return DockerDesktop(
        container_name=os.environ.get("OCULIX_CONTAINER", "oculix-desktop"),
        image=os.environ.get("OCULIX_IMAGE", "xfce-novnc:latest"),
        novnc_port=int(os.environ.get("OCULIX_PORT", "6080")),
        resolution=os.environ.get("OCULIX_RESOLUTION", "1280x800"),
    )


def _error_result(goal: str, desktop: DockerDesktop, exc: Exception) -> dict:
    """Build a failed run result from an exception, keeping the RunResult.to_dict() shape."""
    message = describe_error(exc)
    return {
        "goal": goal,
        "passed": False,
        "summary": f"Task aborted: {message}",
        "steps_count": 0,
        "steps": [],
        "artifact_dir": None,
        "live_view_url": desktop.live_view_url,
        "duration_sec": 0.0,
        "error": message,
        "vlm_retries": 0,
        "vlm_retry_log": [],
    }


def create_mcp_server() -> MCPServer:
    mcp = MCPServer("oculix")

    @mcp.tool()
    def run_task(
        goal: str,
        url: str | None = None,
        assertions: list[str] | None = None,
        max_steps: int = 20,
    ) -> dict:
        """Run an autonomous VLM-driven desktop/browser task inside the xfce-novnc container.

        Failures are reported in the result (``passed: false`` plus an ``error`` message)
        rather than raised, because MCP clients often drop exception text.
        """
        desktop = build_desktop_from_env()
        try:
            vlm = create_vlm_client()
            loop = AgentLoop(desktop=desktop, vlm=vlm)
            result = loop.run(
                goal=goal,
                start_url=url,
                assertions=assertions,
                max_steps=max_steps,
            )
        except Exception as exc:
            # Report setup, desktop and container failures to the caller instead of raising.
            return _error_result(goal, desktop, exc)
        return result.to_dict()

    @mcp.tool()
    def desktop_screenshot() -> dict:
        """Capture the current desktop screen, save it as a PNG, and return metadata + noVNC URL."""
        desktop = build_desktop_from_env()
        frame = desktop.capture()
        out_dir = Path("artifacts") / "mcp"
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        out_path = out_dir / f"screen-{stamp}.png"
        out_path.write_bytes(frame.raw_png)
        return {
            "screenshot": str(out_path),
            "width": frame.width,
            "height": frame.height,
            "live_view_url": desktop.live_view_url,
        }

    @mcp.tool()
    def desktop_action(
        type: ActionType,
        x: int | None = None,
        y: int | None = None,
        end_x: int | None = None,
        end_y: int | None = None,
        direction: Literal["up", "down"] = "down",
        clicks: int = 3,
        text: str | None = None,
        combo: str | None = None,
        url: str | None = None,
        ms: int = 1000,
    ) -> dict:
        """Execute a single low-level GUI action (click, type, key, open_url, etc.) inside the desktop."""
        desktop = build_desktop_from_env()
        action = Action(
            type=type,
            x=x,
            y=y,
            end_x=end_x,
            end_y=end_y,
            direction=direction,
            clicks=clicks,
            text=text,
            combo=combo,
            url=url,
            ms=ms,
        )
        desktop.execute(action)
        return {
            "executed": action.model_dump(exclude_none=True),
            "live_view_url": desktop.live_view_url,
        }

    @mcp.tool()
    def get_live_view_url() -> str:
        """Ensure the xfce-novnc container is running and return the human-viewable noVNC URL."""
        desktop = build_desktop_from_env()
        desktop.ensure_running()
        return desktop.live_view_url

    @mcp.tool()
    def reset_desktop() -> str:
        """Close open browser/terminal windows and clear the browser profile inside the desktop."""
        desktop = build_desktop_from_env()
        desktop.reset()
        return f"Reset completed for {desktop.container_name}"

    return mcp


def run_mcp_stdio() -> None:
    server = create_mcp_server()
    server.run(transport="stdio")
