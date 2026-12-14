"""Unit tests for Oculix core components."""

from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest
from PIL import Image
from pydantic import ValidationError

from oculix.actions import Action
from oculix.agent import AgentLoop
from oculix.desktop import CapturedFrame, _draw_click_marker
from oculix.mcp_server import create_mcp_server
from oculix.runner import run_spec_files
from oculix.vlm import MockVLMClient, OpenAIVLMClient, create_vlm_client, describe_error, extract_json_object, is_transient_vlm_error, reasoning_from_env


def _make_png(width: int = 320, height: int = 200, color: tuple[int, int, int] = (20, 40, 80)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeDesktop:
    """In-memory DesktopController fake for testing AgentLoop and runner."""

    def __init__(self) -> None:
        self.started = False
        self.resets = 0
        self.executed: list[Action] = []
        self.last_clicks: list[tuple[int, int] | None] = []
        self._png = _make_png()

    @property
    def live_view_url(self) -> str:
        return "http://localhost:6080/vnc.html?autoconnect=true&resize=scale"

    def ensure_running(self) -> None:
        self.started = True

    def reset(self) -> None:
        self.resets += 1

    def capture(self, last_click: tuple[int, int] | None = None) -> CapturedFrame:
        self.last_clicks.append(last_click)
        annotated = _draw_click_marker(self._png, *last_click) if last_click else self._png
        return CapturedFrame(width=320, height=200, raw_png=self._png, annotated_png=annotated)

    def execute(self, action: Action) -> None:
        self.executed.append(action)


def test_action_validation() -> None:
    a = Action(type="click", x=100, y=200)
    assert a.click_point() == (100, 200)

    with pytest.raises(ValueError):
        Action(type="click", x=100)

    with pytest.raises(ValueError):
        Action(type="type", text="")

    f = Action(type="finish", passed=True)
    assert f.summary == "Completed"


def test_extract_json_object_handles_fences() -> None:
    raw = 'Here is the action:\n```json\n{"type": "click", "x": 10, "y": 20}\n```'
    assert extract_json_object(raw) == {"type": "click", "x": 10, "y": 20}


def test_agent_loop_tracks_click_and_finishes(tmp_path: Path) -> None:
    desktop = FakeDesktop()
    vlm = MockVLMClient(
        [
            Action(type="click", x=50, y=60, thought="Click search box"),
            Action(type="type", text="hello", thought="Type query"),
            Action(type="finish", passed=True, summary="Verified query"),
        ]
    )
    loop = AgentLoop(desktop=desktop, vlm=vlm)
    result = loop.run(
        goal="Search hello",
        start_url="https://example.com",
        artifact_dir=tmp_path / "run",
    )

    assert result.passed is True
    assert result.summary == "Verified query"
    assert len(result.steps) == 3
    assert desktop.started is True
    assert [a.type for a in desktop.executed] == ["open_url", "click", "type"]
    assert desktop.last_clicks == [None, (50, 60), None]
    assert (tmp_path / "run" / "step_01.png").exists()
    assert (tmp_path / "run" / "step_03.png").exists()


def test_agent_loop_fails_on_max_steps(tmp_path: Path) -> None:
    desktop = FakeDesktop()
    vlm = MockVLMClient([Action(type="wait", ms=50), Action(type="wait", ms=50)])
    loop = AgentLoop(desktop=desktop, vlm=vlm)
    result = loop.run(goal="Never finishes", max_steps=2, artifact_dir=tmp_path / "run")

    assert result.passed is False
    assert "max_steps" in result.summary
    assert len(result.steps) == 2


def test_runner_executes_yaml_and_writes_report(tmp_path: Path) -> None:
    spec_path = tmp_path / "login.yaml"
    spec_path.write_text(
        "url: https://example.com\n"
        "goal: Verify example domain loads\n"
        "assertions:\n"
        "  - Heading is visible\n",
        encoding="utf-8",
    )
    desktop = FakeDesktop()
    vlm = MockVLMClient([Action(type="finish", passed=True, summary="Example domain visible")])

    passed, report_path, results = run_spec_files(
        [spec_path],
        desktop=desktop,
        vlm=vlm,
        output_dir=tmp_path / "out",
    )

    assert passed is True
    assert desktop.resets == 1
    assert len(results) == 1
    assert report_path.exists()
    html_text = report_path.read_text(encoding="utf-8")
    assert "PASS" in html_text
    assert "data:image/png;base64," in html_text
    assert (tmp_path / "out" / "result.json").exists()


def test_mcp_server_registers_expected_tools() -> None:
    import asyncio

    mcp = create_mcp_server()
    tools = asyncio.run(mcp.list_tools())
    tool_names = {t.name for t in tools}
    assert {"run_task", "desktop_screenshot", "desktop_action", "get_live_view_url", "reset_desktop"} <= tool_names


def test_create_vlm_client_openrouter_autodetect(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("OCULIX_PROVIDER", "OCULIX_MODEL", "OCULIX_REASONING", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_REFERER", "OPENROUTER_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")

    client = create_vlm_client()
    assert isinstance(client, OpenAIVLMClient)
    assert client.api_key == "sk-or-test"
    assert client.base_url == "https://openrouter.ai/api/v1"
    assert client.model == "google/gemini-2.5-flash"
    assert client.extra_headers == {"X-Title": "Oculix"}


def test_create_vlm_client_openrouter_explicit_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENROUTER_REFERER", "https://example.com")

    client = create_vlm_client(provider="openrouter", model="anthropic/claude-sonnet-4")
    assert isinstance(client, OpenAIVLMClient)
    assert client.model == "anthropic/claude-sonnet-4"
    assert client.extra_headers == {"X-Title": "Oculix", "HTTP-Referer": "https://example.com"}


class _FakeResponse:
    """Minimal stand-in for httpx.Response in client tests."""

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


def test_reasoning_from_env_parses_shorthand_and_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OCULIX_REASONING", raising=False)
    assert reasoning_from_env() is None

    monkeypatch.setenv("OCULIX_REASONING", "  none  ")
    assert reasoning_from_env() == {"effort": "none"}

    monkeypatch.setenv("OCULIX_REASONING", '{"enabled": false}')
    assert reasoning_from_env() == {"enabled": False}

    monkeypatch.setenv("OCULIX_REASONING", "{not json")
    with pytest.raises(json.JSONDecodeError):
        reasoning_from_env()

    monkeypatch.setenv("OCULIX_REASONING", '["none"]')
    with pytest.raises(ValueError):
        reasoning_from_env()


def test_openai_client_sends_reasoning_only_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict] = []

    def fake_post(url: str, **kwargs: object) -> _FakeResponse:
        captured.append(kwargs["json"])
        return _FakeResponse({"choices": [{"message": {"content": '{"type": "finish", "passed": true}'}}]})

    monkeypatch.setattr("oculix.vlm.httpx.post", fake_post)
    turn = dict(goal="Finish", assertions=[], width=320, height=200, current_png=_make_png(), history=[], step=1, max_steps=1)

    OpenAIVLMClient(api_key="k").next_action(**turn)
    OpenAIVLMClient(api_key="k", reasoning={"effort": "none"}).next_action(**turn)

    assert "reasoning" not in captured[0]
    assert captured[1]["reasoning"] == {"effort": "none"}


def test_create_vlm_client_applies_reasoning_env_to_openrouter_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("OCULIX_REASONING", raising=False)
    assert create_vlm_client(provider="openrouter").reasoning is None

    monkeypatch.setenv("OCULIX_REASONING", "none")
    assert create_vlm_client(provider="openrouter").reasoning == {"effort": "none"}
    assert create_vlm_client(provider="openai").reasoning is None


class FlakyVLMClient:
    """Raises the given exceptions one per call, then returns a scripted action."""

    def __init__(self, failures: list[Exception], action: Action) -> None:
        self._failures = list(failures)
        self._action = action
        self.calls = 0

    def next_action(
        self,
        *,
        goal: str,
        assertions: list[str],
        width: int,
        height: int,
        current_png: bytes,
        history: list,
        step: int,
        max_steps: int,
    ) -> Action:
        self.calls += 1
        if self._failures:
            raise self._failures.pop(0)
        return self._action


def _http_error(status: int, body: str = "", url: str = "https://api.example/v1/chat/completions") -> httpx.HTTPStatusError:
    request = httpx.Request("POST", url)
    return httpx.HTTPStatusError("request failed", request=request, response=httpx.Response(status, request=request, text=body))


def test_transient_vlm_error_classification() -> None:
    with pytest.raises(ValidationError) as invalid:
        Action(type="click", x=100)

    transient = (
        _http_error(408), _http_error(429), _http_error(500), _http_error(503),
        httpx.ConnectError("connection refused"),
        json.JSONDecodeError("Expecting value", "not json", 0),
        invalid.value,
    )
    for exc in transient:
        assert is_transient_vlm_error(exc), exc

    permanent = (_http_error(400), _http_error(401), _http_error(404), RuntimeError("No VLM API key found"))
    for exc in permanent:
        assert not is_transient_vlm_error(exc), exc


def test_describe_error_omits_request_urls() -> None:
    exc = _http_error(401, body='{"error": {"message": "Invalid key"}}', url="https://api.example/v1?key=SECRET-KEY")
    text = describe_error(exc)
    assert "SECRET-KEY" not in text
    assert "HTTP 401" in text
    assert "Invalid key" in text

    decoded = describe_error(json.JSONDecodeError("Expecting value", "not json at all", 0))
    assert "JSONDecodeError" in decoded
    assert "not json at all" in decoded


def test_agent_loop_retries_transient_vlm_failures(tmp_path: Path) -> None:
    vlm = FlakyVLMClient([_http_error(503), _http_error(429)], Action(type="finish", passed=True, summary="ok"))
    loop = AgentLoop(desktop=FakeDesktop(), vlm=vlm, retry_backoff=0)

    result = loop.run(goal="Retry me", artifact_dir=tmp_path / "run")

    assert result.passed is True
    assert result.error is None
    assert len(result.steps) == 1
    assert vlm.calls == 3
    assert result.vlm_retries == 2
    assert "HTTP 503" in result.vlm_retry_log[0]
    assert result.to_dict()["vlm_retry_log"] == result.vlm_retry_log


def test_agent_loop_reports_permanent_vlm_failure_without_retrying(tmp_path: Path) -> None:
    vlm = FlakyVLMClient([RuntimeError("No VLM API key found")], Action(type="finish", passed=True))
    loop = AgentLoop(desktop=FakeDesktop(), vlm=vlm, retry_backoff=0)

    result = loop.run(goal="Never answers", artifact_dir=tmp_path / "run")

    assert result.passed is False
    assert vlm.calls == 1
    assert result.vlm_retries == 0
    assert "step 1" in result.error
    assert "No VLM API key found" in result.error
    assert result.to_dict()["error"] == result.error


def test_agent_loop_gives_up_after_max_retries(tmp_path: Path) -> None:
    vlm = FlakyVLMClient([_http_error(502)] * 10, Action(type="finish", passed=True))
    loop = AgentLoop(desktop=FakeDesktop(), vlm=vlm, max_retries=2, retry_backoff=0)

    result = loop.run(goal="Always down", artifact_dir=tmp_path / "run")

    assert result.passed is False
    assert vlm.calls == 3
    assert result.vlm_retries == 2
    assert "attempt 3/3" in result.error


def test_mcp_run_task_reports_setup_errors_instead_of_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    for var in ("OCULIX_PROVIDER", "OCULIX_MODEL", "OCULIX_REASONING", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    mcp = create_mcp_server()
    outcome = asyncio.run(mcp.call_tool("run_task", {"goal": "anything"}))

    assert "No VLM API key found" in json.dumps(outcome, default=str)
