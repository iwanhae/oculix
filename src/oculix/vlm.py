"""Vision-Language Model (VLM) clients for predicting the next GUI action."""

from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from typing import Protocol

import httpx
from pydantic import ValidationError

from oculix.actions import Action

_SYSTEM_PROMPT = """You are Oculix, an autonomous desktop & browser automation agent controlling a Linux XFCE desktop.
You observe screenshots of the screen (exact pixel dimensions are given in each turn) and output ONE JSON action at a time.

Rules:
- Return ONLY a single valid JSON object matching the action schema below. Do not add extra prose outside JSON.
- Coordinates (x, y) are in exact image pixels: (0, 0) is top-left, ({width}-1, {height}-1) is bottom-right.
- If a red crosshair/circle appears on the screenshot, it marks your previous click location so you can verify accuracy.
- Prefer `open_url` when asked to navigate to a URL for the first time instead of clicking the address bar manually.
- Wait briefly with `wait` if a page or app is still loading.
- Call `finish` with `passed: true` only when you can visually confirm the goal and all assertions are satisfied, or `passed: false` if blocked/failed.

Action schema (pick one `type`):
- {{"type": "click", "x": int, "y": int, "thought": str}}
- {{"type": "double_click", "x": int, "y": int, "thought": str}}
- {{"type": "right_click", "x": int, "y": int, "thought": str}}
- {{"type": "move", "x": int, "y": int, "thought": str}}
- {{"type": "drag", "x": int, "y": int, "end_x": int, "end_y": int, "thought": str}}
- {{"type": "scroll", "x": int, "y": int, "direction": "up"|"down", "clicks": int, "thought": str}}
- {{"type": "type", "text": str, "thought": str}}
- {{"type": "key", "combo": str, "thought": str}}  (xdotool keysym, e.g. "Return", "Tab", "ctrl+l", "Escape")
- {{"type": "open_url", "url": str, "thought": str}}
- {{"type": "wait", "ms": int, "thought": str}}
- {{"type": "finish", "passed": bool, "summary": str, "thought": str}}
"""


@dataclass(frozen=True)
class HistoryEntry:
    """Compressed record of a prior step sent back to the VLM."""

    step: int
    action: Action
    screenshot_png: bytes


class VLMClient(Protocol):
    """Protocol for VLM providers."""

    def next_action(
        self,
        *,
        goal: str,
        assertions: list[str],
        width: int,
        height: int,
        current_png: bytes,
        history: list[HistoryEntry],
        step: int,
        max_steps: int,
    ) -> Action: ...


def extract_json_object(text: str) -> dict:
    """Parse a JSON object from raw model output or fenced code blocks."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def is_transient_vlm_error(exc: BaseException) -> bool:
    """Return True for VLM failures a retry can plausibly fix.

    Covers network faults, rate limits and upstream provider errors (408/409/429/5xx),
    and model output that is not a valid action JSON.
    """
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status in (408, 409, 429) or status >= 500
    return isinstance(exc, (json.JSONDecodeError, ValidationError))


def describe_error(exc: BaseException) -> str:
    """Describe a failure for reports and tool results.

    Never includes request URLs, which can carry API keys (e.g. Gemini's ``key`` query parameter).
    """
    if isinstance(exc, httpx.HTTPStatusError):
        body = " ".join(exc.response.text.split())
        return f"HTTP {exc.response.status_code}: {body[:500]}" if body else f"HTTP {exc.response.status_code}"
    detail = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, json.JSONDecodeError) and exc.doc:
        detail += f" | model output started with: {exc.doc[:200]!r}"
    return detail


def _build_turn_prompt(
    *,
    goal: str,
    assertions: list[str],
    step: int,
    max_steps: int,
    history: list[HistoryEntry],
) -> str:
    lines = [f"Goal: {goal}"]
    if assertions:
        lines.append("Assertions that must hold before finishing with passed=true:")
        for item in assertions:
            lines.append(f"- {item}")
    lines.append(f"Step: {step}/{max_steps}")
    if history:
        lines.append("Recent actions:")
        for entry in history[-6:]:
            lines.append(f"- Step {entry.step}: {entry.action.model_dump_json(exclude_none=True)}")
    lines.append("Inspect the latest screenshot and output the next JSON action.")
    return "\n".join(lines)


class MockVLMClient:
    """Deterministic scripted VLM client for unit tests and local smoke tests."""

    def __init__(self, actions: list[Action]) -> None:
        if not actions:
            raise ValueError("MockVLMClient requires at least one action")
        self._actions = list(actions)
        self._index = 0

    def next_action(
        self,
        *,
        goal: str,
        assertions: list[str],
        width: int,
        height: int,
        current_png: bytes,
        history: list[HistoryEntry],
        step: int,
        max_steps: int,
    ) -> Action:
        if self._index >= len(self._actions):
            return Action(type="finish", passed=True, summary="Mock action sequence completed")
        action = self._actions[self._index]
        self._index += 1
        return action


class GeminiVLMClient:
    """Google Gemini REST API client (uses GEMINI_API_KEY or GOOGLE_API_KEY)."""

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash", timeout: float = 60.0) -> None:
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def next_action(
        self,
        *,
        goal: str,
        assertions: list[str],
        width: int,
        height: int,
        current_png: bytes,
        history: list[HistoryEntry],
        step: int,
        max_steps: int,
    ) -> Action:
        parts: list[dict] = []
        for entry in history[-3:]:
            parts.append({"text": f"Previous step {entry.step} ({entry.action.type}):"})
            parts.append({
                "inline_data": {
                    "mime_type": "image/png",
                    "data": base64.b64encode(entry.screenshot_png).decode("ascii"),
                }
            })
        parts.append({"text": _build_turn_prompt(goal=goal, assertions=assertions, step=step, max_steps=max_steps, history=history)})
        parts.append({
            "inline_data": {
                "mime_type": "image/png",
                "data": base64.b64encode(current_png).decode("ascii"),
            }
        })

        payload = {
            "system_instruction": {"parts": [{"text": _SYSTEM_PROMPT.format(width=width, height=height)}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        resp = httpx.post(url, params={"key": self.api_key}, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return Action.model_validate(extract_json_object(text))


class OpenAIVLMClient:
    """OpenAI-compatible Chat Completions vision client.

    `reasoning` is an OpenRouter extension; only providers that accept the top-level
    ``reasoning`` object (such as OpenRouter) should set it.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: str | None = None,
        timeout: float = 60.0,
        extra_headers: dict[str, str] | None = None,
        reasoning: dict | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.timeout = timeout
        self.extra_headers = dict(extra_headers or {})
        self.reasoning = reasoning

    def next_action(
        self,
        *,
        goal: str,
        assertions: list[str],
        width: int,
        height: int,
        current_png: bytes,
        history: list[HistoryEntry],
        step: int,
        max_steps: int,
    ) -> Action:
        content: list[dict] = []
        for entry in history[-3:]:
            b64 = base64.b64encode(entry.screenshot_png).decode("ascii")
            content.append({"type": "text", "text": f"Previous step {entry.step} ({entry.action.type}):"})
            content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})

        content.append({"type": "text", "text": _build_turn_prompt(goal=goal, assertions=assertions, step=step, max_steps=max_steps, history=history)})
        cur_b64 = base64.b64encode(current_png).decode("ascii")
        content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{cur_b64}"}})

        payload = {
            "model": self.model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT.format(width=width, height=height)},
                {"role": "user", "content": content},
            ],
        }
        if self.reasoning:
            payload["reasoning"] = self.reasoning
        headers = {"Authorization": f"Bearer {self.api_key}", **self.extra_headers}
        resp = httpx.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"]
        return Action.model_validate(extract_json_object(text))


class AnthropicVLMClient:
    """Anthropic Messages API vision client."""

    def __init__(self, api_key: str, model: str = "claude-sonnet-4-20250514", timeout: float = 60.0) -> None:
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def next_action(
        self,
        *,
        goal: str,
        assertions: list[str],
        width: int,
        height: int,
        current_png: bytes,
        history: list[HistoryEntry],
        step: int,
        max_steps: int,
    ) -> Action:
        content: list[dict] = []
        for entry in history[-3:]:
            b64 = base64.b64encode(entry.screenshot_png).decode("ascii")
            content.append({"type": "text", "text": f"Previous step {entry.step} ({entry.action.type}):"})
            content.append({
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": b64},
            })

        content.append({"type": "text", "text": _build_turn_prompt(goal=goal, assertions=assertions, step=step, max_steps=max_steps, history=history)})
        content.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": base64.b64encode(current_png).decode("ascii"),
            },
        })

        payload = {
            "model": self.model,
            "max_tokens": 512,
            "temperature": 0.1,
            "system": _SYSTEM_PROMPT.format(width=width, height=height),
            "messages": [{"role": "user", "content": content}],
        }
        resp = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
            json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        blocks = resp.json()["content"]
        text = "".join(b["text"] for b in blocks if b.get("type") == "text")
        return Action.model_validate(extract_json_object(text))


def reasoning_from_env() -> dict | None:
    """Parse OCULIX_REASONING into the API ``reasoning`` object.

    Accepts a shorthand effort level (``none``, ``low``, ``high``, ...) or a JSON object
    (e.g. ``{"enabled": false}``). Returns None when the variable is unset or blank.
    """
    raw = (os.environ.get("OCULIX_REASONING") or "").strip()
    if not raw:
        return None
    if raw[0] in "{[":
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("OCULIX_REASONING must be a JSON object or an effort level such as 'none'")
        return value
    return {"effort": raw}


def create_vlm_client(provider: str | None = None, model: str | None = None) -> VLMClient:
    """Create a VLM client from explicit arguments or environment variables."""
    chosen = (provider or os.environ.get("OCULIX_PROVIDER") or "").strip().lower()
    chosen_model = model or os.environ.get("OCULIX_MODEL")

    gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    openai_key = os.environ.get("OPENAI_API_KEY")
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY")
    openrouter_key = os.environ.get("OPENROUTER_API_KEY")

    if not chosen:
        if gemini_key:
            chosen = "gemini"
        elif anthropic_key:
            chosen = "anthropic"
        elif openai_key:
            chosen = "openai"
        elif openrouter_key:
            chosen = "openrouter"
        else:
            raise RuntimeError(
                "No VLM API key found. Set GEMINI_API_KEY (or GOOGLE_API_KEY), "
                "ANTHROPIC_API_KEY, OPENAI_API_KEY, or OPENROUTER_API_KEY."
            )

    if chosen == "gemini":
        if not gemini_key:
            raise RuntimeError("GEMINI_API_KEY or GOOGLE_API_KEY must be set for provider='gemini'")
        return GeminiVLMClient(api_key=gemini_key, model=chosen_model or "gemini-2.5-flash")
    if chosen == "openai":
        if not openai_key:
            raise RuntimeError("OPENAI_API_KEY must be set for provider='openai'")
        return OpenAIVLMClient(
            api_key=openai_key,
            model=chosen_model or "gpt-4o-mini",
            base_url=os.environ.get("OPENAI_BASE_URL"),
        )
    if chosen == "anthropic":
        if not anthropic_key:
            raise RuntimeError("ANTHROPIC_API_KEY must be set for provider='anthropic'")
        return AnthropicVLMClient(api_key=anthropic_key, model=chosen_model or "claude-sonnet-4-20250514")
    if chosen == "openrouter":
        if not openrouter_key:
            raise RuntimeError("OPENROUTER_API_KEY must be set for provider='openrouter'")
        headers = {"X-Title": "Oculix"}
        referer = os.environ.get("OPENROUTER_REFERER")
        if referer:
            headers["HTTP-Referer"] = referer
        return OpenAIVLMClient(
            api_key=openrouter_key,
            model=chosen_model or "google/gemini-2.5-flash",
            base_url=os.environ.get("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1",
            extra_headers=headers,
            reasoning=reasoning_from_env(),
        )

    raise ValueError(f"Unsupported VLM provider: {chosen!r}")
