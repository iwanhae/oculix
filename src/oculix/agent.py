"""Core autonomous capture-reason-act loop."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from oculix.actions import Action
from oculix.desktop import DesktopController
from oculix.vlm import HistoryEntry, VLMClient


@dataclass
class StepRecord:
    """Recorded single step of an agent run."""

    step: int
    action: Action
    screenshot_path: Path


@dataclass
class RunResult:
    """Outcome of a complete agent run."""

    goal: str
    passed: bool
    summary: str
    steps: list[StepRecord] = field(default_factory=list)
    artifact_dir: Path | None = None
    live_view_url: str = ""
    duration_sec: float = 0.0

    def to_dict(self) -> dict:
        return {
            "goal": self.goal,
            "passed": self.passed,
            "summary": self.summary,
            "steps_count": len(self.steps),
            "steps": [
                {
                    "step": s.step,
                    "action": s.action.model_dump(exclude_none=True),
                    "screenshot": str(s.screenshot_path),
                }
                for s in self.steps
            ],
            "artifact_dir": str(self.artifact_dir) if self.artifact_dir else None,
            "live_view_url": self.live_view_url,
            "duration_sec": round(self.duration_sec, 2),
        }


class AgentLoop:
    """Drives a DesktopController using a VLMClient until finish or max_steps."""

    def __init__(self, desktop: DesktopController, vlm: VLMClient) -> None:
        self.desktop = desktop
        self.vlm = vlm

    def run(
        self,
        *,
        goal: str,
        start_url: str | None = None,
        assertions: list[str] | None = None,
        max_steps: int = 20,
        artifact_dir: Path | None = None,
    ) -> RunResult:
        started = time.monotonic()
        assertions_list = assertions or []

        if artifact_dir is None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            artifact_dir = Path("artifacts") / f"run-{stamp}"
        artifact_dir.mkdir(parents=True, exist_ok=True)

        self.desktop.ensure_running()
        if start_url:
            self.desktop.execute(Action(type="open_url", url=start_url, thought="Open initial URL"))

        history: list[HistoryEntry] = []
        steps: list[StepRecord] = []
        last_click: tuple[int, int] | None = None

        for step_num in range(1, max_steps + 1):
            frame = self.desktop.capture(last_click=last_click)
            shot_path = artifact_dir / f"step_{step_num:02d}.png"
            shot_path.write_bytes(frame.annotated_png)

            action = self.vlm.next_action(
                goal=goal,
                assertions=assertions_list,
                width=frame.width,
                height=frame.height,
                current_png=frame.annotated_png,
                history=history,
                step=step_num,
                max_steps=max_steps,
            )

            steps.append(StepRecord(step=step_num, action=action, screenshot_path=shot_path))
            history.append(HistoryEntry(step=step_num, action=action, screenshot_png=frame.annotated_png))

            if action.type == "finish":
                return RunResult(
                    goal=goal,
                    passed=bool(action.passed),
                    summary=action.summary or "Finished",
                    steps=steps,
                    artifact_dir=artifact_dir,
                    live_view_url=self.desktop.live_view_url,
                    duration_sec=time.monotonic() - started,
                )

            self.desktop.execute(action)
            last_click = action.click_point()

        return RunResult(
            goal=goal,
            passed=False,
            summary=f"Reached max_steps ({max_steps}) without calling finish.",
            steps=steps,
            artifact_dir=artifact_dir,
            live_view_url=self.desktop.live_view_url,
            duration_sec=time.monotonic() - started,
        )
