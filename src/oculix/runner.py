"""YAML E2E test spec loader and self-contained HTML report generator."""

from __future__ import annotations

import base64
import html
import json
from datetime import datetime, timezone
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from oculix.agent import AgentLoop, RunResult
from oculix.desktop import DesktopController
from oculix.vlm import VLMClient


class TestSpec(BaseModel):
    """Single E2E test case definition loaded from YAML."""

    name: str
    goal: str
    url: str | None = None
    assertions: list[str] = Field(default_factory=list)
    max_steps: int = Field(default=20, ge=1, le=100)
    reset_before: bool = True


def load_spec(path: Path) -> TestSpec:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Spec file {path} must contain a YAML mapping")
    if "name" not in data:
        data["name"] = path.stem
    return TestSpec.model_validate(data)


def render_html_report(results: list[tuple[TestSpec, RunResult]]) -> str:
    """Render a standalone HTML report with inline base64 step screenshots."""
    passed_count = sum(1 for _, r in results if r.passed)
    total_count = len(results)
    sections: list[str] = []

    for spec, res in results:
        badge_cls = "pass" if res.passed else "fail"
        badge_txt = "PASS" if res.passed else "FAIL"
        step_cards: list[str] = []
        for s in res.steps:
            b64 = base64.b64encode(s.screenshot_path.read_bytes()).decode("ascii")
            action_json = html.escape(s.action.model_dump_json(exclude_none=True))
            step_cards.append(
                f"""
                <div class="step">
                  <div class="step-meta"><strong>Step {s.step}</strong> <code>{action_json}</code></div>
                  <img src="data:image/png;base64,{b64}" alt="Step {s.step}" />
                </div>
                """
            )

        sections.append(
            f"""
            <section class="spec">
              <h2><span class="badge {badge_cls}">{badge_txt}</span> {html.escape(spec.name)}</h2>
              <p><strong>Goal:</strong> {html.escape(spec.goal)}</p>
              <p><strong>Summary:</strong> {html.escape(res.summary)} ({res.duration_sec:.1f}s, {len(res.steps)} steps)</p>
              <div class="steps">{"".join(step_cards)}</div>
            </section>
            """
        )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Oculix E2E Report</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; margin: 2rem auto; max-width: 1080px; color: #111827; background: #f9fafb; }}
    header {{ margin-bottom: 2rem; }}
    .spec {{ background: #fff; border: 1px solid #e5e7eb; border-radius: 10px; padding: 1.25rem; margin-bottom: 1.5rem; }}
    .badge {{ display: inline-block; padding: 0.2rem 0.6rem; border-radius: 999px; font-size: 0.8rem; color: #fff; margin-right: 0.5rem; }}
    .pass {{ background: #16a34a; }}
    .fail {{ background: #dc2626; }}
    .steps {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(360px, 1fr)); gap: 1rem; margin-top: 1rem; }}
    .step {{ border: 1px solid #e5e7eb; border-radius: 8px; padding: 0.75rem; background: #fcfcfd; }}
    .step-meta {{ font-size: 0.8rem; margin-bottom: 0.5rem; word-break: break-word; }}
    .step img {{ width: 100%; border-radius: 4px; border: 1px solid #d1d5db; }}
    code {{ background: #f3f4f6; padding: 0.1rem 0.3rem; border-radius: 4px; }}
  </style>
</head>
<body>
  <header>
    <h1>Oculix E2E Report</h1>
    <p>{passed_count}/{total_count} specs passed</p>
  </header>
  {"".join(sections)}
</body>
</html>
"""


def run_spec_files(
    paths: list[Path],
    *,
    desktop: DesktopController,
    vlm: VLMClient,
    output_dir: Path | None = None,
) -> tuple[bool, Path, list[tuple[TestSpec, RunResult]]]:
    """Execute one or more YAML spec files and write result.json + report.html."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    root_out = output_dir or (Path("artifacts") / f"suite-{stamp}")
    root_out.mkdir(parents=True, exist_ok=True)

    loop = AgentLoop(desktop=desktop, vlm=vlm)
    results: list[tuple[TestSpec, RunResult]] = []

    for path in paths:
        spec = load_spec(path)
        if spec.reset_before:
            desktop.reset()
        spec_dir = root_out / spec.name
        res = loop.run(
            goal=spec.goal,
            start_url=spec.url,
            assertions=spec.assertions,
            max_steps=spec.max_steps,
            artifact_dir=spec_dir,
        )
        results.append((spec, res))

    summary_payload = {
        "passed": all(r.passed for _, r in results),
        "total": len(results),
        "passed_count": sum(1 for _, r in results if r.passed),
        "results": [{"spec": s.model_dump(), "run": r.to_dict()} for s, r in results],
    }
    (root_out / "result.json").write_text(json.dumps(summary_payload, indent=2), encoding="utf-8")
    report_path = root_out / "report.html"
    report_path.write_text(render_html_report(results), encoding="utf-8")

    return bool(summary_payload["passed"]), report_path, results
