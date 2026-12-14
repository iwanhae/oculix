"""Action schema for desktop and browser control."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

ActionType = Literal[
    "click",
    "double_click",
    "right_click",
    "move",
    "drag",
    "scroll",
    "type",
    "key",
    "open_url",
    "wait",
    "finish",
]


class Action(BaseModel):
    """Single discrete GUI or lifecycle action produced by a VLM or caller."""

    type: ActionType
    thought: str | None = None
    x: int | None = Field(default=None, ge=0)
    y: int | None = Field(default=None, ge=0)
    end_x: int | None = Field(default=None, ge=0)
    end_y: int | None = Field(default=None, ge=0)
    direction: Literal["up", "down"] = "down"
    clicks: int = Field(default=3, ge=1, le=50)
    text: str | None = None
    combo: str | None = None
    url: str | None = None
    ms: int = Field(default=1000, ge=50, le=30000)
    passed: bool | None = None
    summary: str | None = None

    @model_validator(mode="after")
    def _validate_fields_for_type(self) -> Action:
        if self.type in {"click", "double_click", "right_click", "move", "scroll"}:
            if self.x is None or self.y is None:
                raise ValueError(f"Action '{self.type}' requires x and y coordinates")
        elif self.type == "drag":
            if None in (self.x, self.y, self.end_x, self.end_y):
                raise ValueError("Action 'drag' requires x, y, end_x, and end_y")
        elif self.type == "type":
            if not self.text:
                raise ValueError("Action 'type' requires non-empty text")
        elif self.type == "key":
            if not self.combo:
                raise ValueError("Action 'key' requires combo (e.g. 'Return', 'ctrl+l')")
        elif self.type == "open_url":
            if not self.url:
                raise ValueError("Action 'open_url' requires url")
        elif self.type == "finish":
            if self.passed is None:
                raise ValueError("Action 'finish' requires passed=true|false")
            if not self.summary:
                self.summary = "Completed" if self.passed else "Failed"
        return self

    def click_point(self) -> tuple[int, int] | None:
        """Return pointer target if this action positions the mouse at (x, y)."""
        if self.type in {"click", "double_click", "right_click"} and self.x is not None and self.y is not None:
            return (self.x, self.y)
        if self.type == "drag" and self.end_x is not None and self.end_y is not None:
            return (self.end_x, self.end_y)
        return None
