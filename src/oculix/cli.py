"""Command-line interface for Oculix."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from oculix.agent import AgentLoop
from oculix.desktop import DockerDesktop
from oculix.mcp_server import run_mcp_stdio
from oculix.runner import run_spec_files
from oculix.vlm import create_vlm_client


def _add_container_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--name", default="oculix-desktop", help="Docker container name (default: oculix-desktop)")
    parser.add_argument("--image", default="xfce-novnc:latest", help="Docker image (default: xfce-novnc:latest)")
    parser.add_argument("--port", type=int, default=6080, help="Host port mapped to noVNC 6080 (default: 6080)")
    parser.add_argument("--resolution", default="1280x800", help="Desktop resolution WxH (default: 1280x800)")


def _desktop_from_args(args: argparse.Namespace) -> DockerDesktop:
    return DockerDesktop(
        container_name=args.name,
        image=args.image,
        novnc_port=args.port,
        resolution=args.resolution,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oculix", description="Oculix desktop/browser automation agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p_up = sub.add_parser("up", help="Start the xfce-novnc desktop container")
    _add_container_args(p_up)

    p_down = sub.add_parser("down", help="Stop the xfce-novnc desktop container")
    _add_container_args(p_down)

    p_reset = sub.add_parser("reset", help="Reset open windows and browser profile inside the container")
    _add_container_args(p_reset)

    p_shot = sub.add_parser("screenshot", help="Capture a screenshot from the running desktop")
    _add_container_args(p_shot)
    p_shot.add_argument("--out", type=Path, default=Path("screenshot.png"), help="Output PNG path")

    p_run = sub.add_parser("run", help="Run an autonomous VLM task on the desktop")
    _add_container_args(p_run)
    p_run.add_argument("goal", help="Natural language task goal")
    p_run.add_argument("--url", default=None, help="Optional initial URL to open")
    p_run.add_argument("--max-steps", type=int, default=20, help="Maximum VLM steps (default: 20)")
    p_run.add_argument("--provider", default=None, help="VLM provider (gemini|openai|anthropic|openrouter)")
    p_run.add_argument("--model", default=None, help="VLM model name override")

    p_test = sub.add_parser("test", help="Run YAML E2E test specs and generate HTML/JSON reports")
    _add_container_args(p_test)
    p_test.add_argument("specs", nargs="+", type=Path, help="YAML spec file paths")
    p_test.add_argument("--out-dir", type=Path, default=None, help="Artifacts output directory")
    p_test.add_argument("--provider", default=None, help="VLM provider (gemini|openai|anthropic|openrouter)")
    p_test.add_argument("--model", default=None, help="VLM model name override")

    sub.add_parser("mcp", help="Start the Oculix MCP server over stdio")

    args = parser.parse_args(argv)

    if args.command == "mcp":
        run_mcp_stdio()
        return 0

    desktop = _desktop_from_args(args)

    if args.command == "up":
        desktop.ensure_running()
        print(f"Desktop ready: {desktop.live_view_url}")
        return 0

    if args.command == "down":
        desktop.stop()
        print(f"Stopped container: {desktop.container_name}")
        return 0

    if args.command == "reset":
        desktop.reset()
        print(f"Reset desktop: {desktop.container_name}")
        return 0

    if args.command == "screenshot":
        frame = desktop.capture()
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(frame.raw_png)
        print(f"Saved {frame.width}x{frame.height} screenshot to {args.out}")
        return 0

    if args.command == "run":
        vlm = create_vlm_client(provider=args.provider, model=args.model)
        loop = AgentLoop(desktop=desktop, vlm=vlm)
        result = loop.run(goal=args.goal, start_url=args.url, max_steps=args.max_steps)
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return 0 if result.passed else 1

    if args.command == "test":
        vlm = create_vlm_client(provider=args.provider, model=args.model)
        passed, report_path, results = run_spec_files(
            args.specs,
            desktop=desktop,
            vlm=vlm,
            output_dir=args.out_dir,
        )
        for spec, res in results:
            status = "PASS" if res.passed else "FAIL"
            print(f"[{status}] {spec.name}: {res.summary} ({len(res.steps)} steps)")
        print(f"Report: {report_path}")
        return 0 if passed else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
