"""The Gemini ModelClient with fake transports and a fake SDK client: no model is ever called."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from google.genai import types

from agent_harness.contracts.v1.model_io import (
    CallPart,
    ModelRequest,
    ResultPart,
    TextPart,
    Turn,
)
from agent_harness.contracts.v1.models import ToolSpec
from agent_harness.contracts.v1.seeds import derive_sampling_seed
from agent_harness.llm.cache import ResponseCache
from agent_harness.llm.cache_key import cache_key
from agent_harness.llm.errors import (
    BillingStop,
    ModelConfigError,
    ModelRequestFailed,
    QuotaExhausted,
    ReservationExhausted,
    RetriesExhausted,
)
from agent_harness.llm.gemini import (
    GeminiModelClient,
    GenerationSettings,
    GoogleGenAITransport,
    Pacer,
    ProviderError,
    RawResponse,
    classify,
    complete_request,
    parse_sdk_response,
    retry_delay_s,
    sdk_arguments,
)
from agent_harness.llm.ledger import QuotaLedger

NOW = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)
SPEC = ToolSpec(
    name="list_mail", description="List mail.", parameters={"type": "object", "properties": {}}
)
REQUEST = ModelRequest(
    system="be brief",
    turns=(Turn(role="user", parts=(TextPart(kind="text", text="hi"),)),),
    tools=(SPEC,),
)
OK = RawResponse((TextPart(kind="text", text="hello"),), "STOP", 10, 3, 2, 15)


class FakeTransport:
    def __init__(self, *outcomes: RawResponse | ProviderError) -> None:
        self.outcomes = list(outcomes)
        self.sent: list[Mapping[str, Any]] = []

    async def send(self, request: Mapping[str, Any]) -> RawResponse:
        self.sent.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, ProviderError):
            raise outcome
        return outcome


async def no_sleep(seconds: float) -> None:
    SLEPT.append(seconds)


SLEPT: list[float] = []


def make(tmp_path: Path, transport: FakeTransport, *, pair: str | None = None, **caps: int) -> Any:
    values = {"daily_cap": 20, "attempt_cap": 100, "retry_cap": 10} | caps
    led = QuotaLedger(
        tmp_path / "ledger.json",
        model="gemini-test",
        clock=lambda: NOW,
        daily_cap=values["daily_cap"],
        attempt_cap=values["attempt_cap"],
        retry_cap=values["retry_cap"],
    )
    if pair is not None:
        led.start_pair(pair, 3, 1, rpm=10)
    client = GeminiModelClient(
        model_id="gemini-test",
        task_id="t-test-01",
        trial=2,
        transport=transport,
        cache=ResponseCache(tmp_path / "cache"),
        ledger=led,
        pacer=Pacer(rpm=1000),
        pair_id=pair,
        sleep=no_sleep,
    )
    return client, led


def test_complete_request_holds_everything_that_changes_the_response() -> None:
    body = complete_request(REQUEST, model_id="gemini-test", seed=7, settings=GenerationSettings())
    assert body == {
        "model": "gemini-test",
        "system_instruction": "be brief",
        "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
        "tools": [
            {
                "function_declarations": [
                    {
                        "name": "list_mail",
                        "description": "List mail.",
                        "parameters_json_schema": {"type": "object", "properties": {}},
                    }
                ]
            }
        ],
        "generation_config": {"candidate_count": 1, "seed": 7},
    }
    settings = GenerationSettings(max_output_tokens=512, thinking_level="LOW")
    config = complete_request(REQUEST, model_id="m", seed=7, settings=settings)["generation_config"]
    assert config == {
        "candidate_count": 1,
        "max_output_tokens": 512,
        "thinking_config": {"thinking_level": "LOW"},
        "seed": 7,
    }
    assert "temperature" not in json.dumps(body)  # default sampling (section 5.2)


def test_parts_carry_ids_signatures_and_results() -> None:
    turns = (
        Turn(role="user", parts=(TextPart(kind="text", text="go"),)),
        Turn(
            role="model",
            parts=(CallPart(kind="call", name="f", args={"a": 1}, id="c1", signature="c2lnbg=="),),
        ),
        Turn(
            role="user",
            parts=(
                ResultPart(kind="result", name="f", content="{}", is_error=False, call_id="c1"),
                ResultPart(kind="result", name="g", content="bad", is_error=True),
            ),
        ),
    )
    body = complete_request(
        ModelRequest(system="s", turns=turns, tools=()),
        model_id="m",
        seed=1,
        settings=GenerationSettings(),
    )
    contents: Any = body["contents"]
    assert contents[1]["parts"] == [
        {
            "function_call": {"name": "f", "args": {"a": 1}, "id": "c1"},
            "thought_signature": "c2lnbg==",
        }
    ]
    assert contents[2]["parts"] == [
        {"function_response": {"name": "f", "response": {"output": "{}"}, "id": "c1"}},
        {"function_response": {"name": "g", "response": {"error": "bad"}}},
    ]
    assert body["tools"] == []
    sdk = sdk_arguments(body)
    assert sdk["contents"][1]["parts"][0]["thought_signature"] == b"sign"
    assert sdk["config"]["automatic_function_calling"] == {"disable": True}
    assert sdk["config"]["tools"] is None and sdk["config"]["seed"] == 1


def test_a_call_sends_once_records_tokens_and_caches(tmp_path: Path) -> None:
    transport = FakeTransport(OK)
    client, led = make(tmp_path, transport)
    first = asyncio.run(client.generate(REQUEST))
    assert (first.text, first.cache_hit, first.finish_reason) == ("hello", False, "STOP")
    assert (first.tokens.input, first.tokens.output, first.tokens.thinking) == (10, 3, 2)
    body = transport.sent[0]
    assert body["generation_config"]["seed"] == derive_sampling_seed("t-test-01", 2)
    assert first.request_hash == cache_key("t-test-01", 2, body).request_hash
    assert (led.used_today, led.token_counts()) == (1, [15])
    again = asyncio.run(client.generate(REQUEST))  # same complete request: the cache answers
    assert again.cache_hit and again.tokens == first.tokens and again.provider_latency_s is None
    assert len(transport.sent) == 1 and led.used_today == 1


def test_missing_token_counts_are_flagged_as_unreported(tmp_path: Path) -> None:
    """A14: an omitted count is 0 and listed in ``unreported``; the provider's total, when given,
    still reaches the ledger."""
    client, led = make(tmp_path, FakeTransport(RawResponse((), "STOP", 7, None, None, 9)))
    response = asyncio.run(client.generate(REQUEST))
    assert (response.tokens.output, response.tokens.thinking) == (0, 0)
    assert response.tokens.unreported == ("output", "thinking")
    assert led.token_counts() == [9]


def test_an_unknown_total_stays_out_of_the_ledger(tmp_path: Path) -> None:
    """A14: no provider total and a count missing means the total is unknown, not a sum."""
    client, led = make(tmp_path, FakeTransport(RawResponse((), "STOP", 7, 3, None, None)))
    response = asyncio.run(client.generate(REQUEST))
    assert response.tokens.unreported == ("thinking",)
    assert led.token_counts() == []  # before A14 this recorded 10, as if thinking were 0


def test_fully_reported_counts_have_no_unreported_and_sum_into_the_ledger(tmp_path: Path) -> None:
    client, led = make(tmp_path, FakeTransport(RawResponse((), "STOP", 7, 3, 2, None)))
    response = asyncio.run(client.generate(REQUEST))
    assert response.tokens.unreported == () and led.token_counts() == [12]


def test_transient_failures_are_retried_and_counted(tmp_path: Path) -> None:
    SLEPT.clear()
    transport = FakeTransport(
        ProviderError("transient", "503"),
        ProviderError("transient", "429 per minute", retry_after_s=33.0),
        OK,
    )
    client, led = make(tmp_path, transport)
    assert asyncio.run(client.generate(REQUEST)).text == "hello"
    assert (led.attempts_total, led.retries_total) == (3, 2)
    assert SLEPT == [2.0, 33.0]


def test_retry_limit_and_pair_retry_reserve(tmp_path: Path) -> None:
    client, _ = make(tmp_path / "a", FakeTransport(*[ProviderError("transient", "503")] * 5))
    with pytest.raises(RetriesExhausted):
        asyncio.run(client.generate(REQUEST))
    client, led = make(
        tmp_path / "b", FakeTransport(*[ProviderError("transient", "503")] * 3), pair="p1"
    )
    with pytest.raises(ReservationExhausted, match="A = 1"):
        asyncio.run(client.generate(REQUEST))
    assert led.pair_use("p1") == (2, 1)


@pytest.mark.parametrize(
    ("kind", "error"),
    [
        ("daily_quota", QuotaExhausted),
        ("billing", BillingStop),
        ("fatal", ModelConfigError),
        ("permanent", ModelRequestFailed),
    ],
)
def test_stopping_failures(tmp_path: Path, kind: Any, error: type[Exception]) -> None:
    client, led = make(tmp_path, FakeTransport(ProviderError(kind, "x")))
    with pytest.raises(error):
        asyncio.run(client.generate(REQUEST))
    assert led.attempts_total == 1
    if kind in ("daily_quota", "billing"):
        with pytest.raises((QuotaExhausted, BillingStop)):
            led.begin_attempt(retry=False, pair_id=None)


def test_ledger_refusal_means_nothing_is_sent(tmp_path: Path) -> None:
    transport = FakeTransport(OK)
    client, led = make(tmp_path, transport, daily_cap=0)
    with pytest.raises(QuotaExhausted):
        asyncio.run(client.generate(REQUEST))
    assert transport.sent == []
    with pytest.raises(ValueError, match="another model"):
        GeminiModelClient(
            model_id="other",
            task_id="t",
            trial=1,
            transport=transport,
            cache=ResponseCache(tmp_path),
            ledger=led,
            pacer=Pacer(rpm=1),
        )


def test_classification_matches_sql() -> None:
    assert classify(429, "GenerateRequestsPerDayPerProject quota, check billing") == "daily_quota"
    assert classify(429, "per minute; check your plan and billing details") == "transient"
    assert classify(403, "billing account required") == "billing"
    assert classify(503, "unavailable") == "transient"
    assert classify(404, "model not found") == "fatal"
    assert classify(None, "socket closed") == "permanent"
    assert retry_delay_s('{"retryDelay": "33s"}') == 33.0 and retry_delay_s("none") is None


def test_pacer_keeps_to_the_rate() -> None:
    now = [0.0]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    pacer = Pacer(rpm=2, clock=lambda: now[0], sleep=sleep)

    async def three() -> None:
        for _ in range(3):
            await pacer.wait()

    asyncio.run(three())
    assert len(slept) == 1 and slept[0] == pytest.approx(60.05)


def sdk_response(parts: list[types.Part], finish: Any = types.FinishReason.STOP) -> Any:
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(content=types.Content(role="model", parts=parts), finish_reason=finish)
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=11,
            candidates_token_count=4,
            thoughts_token_count=6,
            total_token_count=21,
        ),
    )


def test_sdk_response_parsing() -> None:
    raw = parse_sdk_response(
        sdk_response(
            [
                types.Part(text="thinking...", thought=True),
                types.Part(text="Let me check.", thought_signature=b"sig1"),
                types.Part(
                    function_call=types.FunctionCall(name="list_mail", args={"n": 2}, id="call-1"),
                    thought_signature=b"sig2",
                ),
            ]
        )
    )
    assert raw.parts == (
        TextPart(kind="text", text="Let me check.", signature=base64.b64encode(b"sig1").decode()),
        CallPart(
            kind="call",
            name="list_mail",
            args={"n": 2},
            id="call-1",
            signature=base64.b64encode(b"sig2").decode(),
        ),
    )
    assert (
        raw.finish_reason,
        raw.input_tokens,
        raw.output_tokens,
        raw.thinking_tokens,
        raw.total_tokens,
    ) == ("STOP", 11, 4, 6, 21)
    blocked = types.GenerateContentResponse(
        prompt_feedback=types.GenerateContentResponsePromptFeedback(
            block_reason=types.BlockedReason.SAFETY
        )
    )
    assert (
        parse_sdk_response(blocked).parts == ()
        and parse_sdk_response(blocked).finish_reason == "SAFETY"
    )


class FakeModels:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.kwargs: dict[str, Any] = {}

    async def generate_content(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class FakeSdkClient:
    def __init__(self, outcome: Any) -> None:
        self.aio = type("Aio", (), {})()
        self.aio.models = FakeModels(outcome)


def test_google_transport_sends_sdk_arguments_and_maps_the_response() -> None:
    client = FakeSdkClient(sdk_response([types.Part(text="done")]))
    transport = GoogleGenAITransport(client)
    body = complete_request(REQUEST, model_id="gemini-test", seed=5, settings=GenerationSettings())
    raw = asyncio.run(transport.send(body))
    assert raw.parts == (TextPart(kind="text", text="done"),)
    sent = client.aio.models.kwargs
    assert sent["model"] == "gemini-test" and sent["config"]["system_instruction"] == "be brief"
    types.GenerateContentConfig.model_validate(sent["config"])  # the SDK accepts the config


def test_google_transport_classifies_and_scrubs_errors() -> None:
    from google.genai import errors

    secret = "AIza-synthetic-not-a-real-key"  # noqa: S105 - synthetic
    violation = {"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}
    body = {
        "code": 429,
        "message": f"quota for {secret}",
        "status": "RESOURCE_EXHAUSTED",
        "details": [{"violations": [violation]}],
    }
    error = errors.ClientError(429, {"error": body})
    transport = GoogleGenAITransport(FakeSdkClient(error), secret=secret)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(
            transport.send(
                complete_request(REQUEST, model_id="m", seed=1, settings=GenerationSettings())
            )
        )
    assert caught.value.kind == "daily_quota" and secret not in str(caught.value)


def test_google_transport_needs_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SEC_GEMINI_API_KEY", raising=False)
    with pytest.raises(ModelConfigError, match="SEC_GEMINI_API_KEY"):
        GoogleGenAITransport()


# --- review corrections (A13) ---------------------------------------------------------------------


def test_network_errors_are_transient() -> None:
    import httpx

    from agent_harness.llm.gemini import is_network_error

    assert classify(None, "ConnectError: reset", network=True) == "transient"
    assert classify(None, "socket closed") == "permanent"  # no evidence it was the network
    request = httpx.Request("POST", "https://example.invalid")
    for exc in (
        httpx.ConnectError("reset", request=request),
        httpx.ReadTimeout("slow", request=request),
        TimeoutError(),
        ConnectionResetError(),
    ):
        assert is_network_error(exc), exc
    wrapped = RuntimeError("sdk wrapper")
    wrapped.__cause__ = httpx.ConnectError("reset", request=request)
    assert is_network_error(wrapped) and not is_network_error(ValueError("bad"))


def test_google_transport_retries_network_failures_via_the_client(tmp_path: Path) -> None:
    import httpx

    request = httpx.Request("POST", "https://example.invalid")
    transport = GoogleGenAITransport(FakeSdkClient(httpx.ConnectError("reset", request=request)))
    with pytest.raises(ProviderError) as caught:
        asyncio.run(transport.send(complete_request(REQUEST, model_id="m", seed=1,
                                                    settings=GenerationSettings())))  # fmt: skip
    assert caught.value.kind == "transient"
    SLEPT.clear()
    client, led = make(tmp_path, FakeTransport(ProviderError("transient", "ConnectError"), OK))
    assert asyncio.run(client.generate(REQUEST)).text == "hello"
    assert led.retries_total == 1


def test_google_transport_sets_a_request_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    from google import genai

    seen: dict[str, Any] = {}

    class Recorder:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)

    monkeypatch.setenv("SEC_GEMINI_API_KEY", "synthetic-test-value")
    monkeypatch.setattr(genai, "Client", Recorder)
    GoogleGenAITransport(timeout_s=12.5)
    assert seen["http_options"].timeout == 12500  # milliseconds, per google-genai


def test_network_classification_has_no_false_positives_or_negatives() -> None:
    """A13 follow-up: explicit types only; permanent request errors are never retried."""
    import socket

    import httpcore
    import httpx

    from agent_harness.llm.gemini import is_network_error

    request = httpx.Request("GET", "https://example.invalid")
    response = httpx.Response(404, request=request)
    permanent = [
        httpx.InvalidURL("not a url"),
        httpx.HTTPStatusError("404", request=request, response=response),
        httpx.UnsupportedProtocol("ftp://", request=request),
        httpx.LocalProtocolError("bad header", request=request),
        httpx.ProxyError("proxy refused", request=request),
        httpx.DecodingError("bad body", request=request),
        httpcore.UnsupportedProtocol("ftp"),
        ValueError("bad"),
        RuntimeError("sdk bug"),
    ]
    for exc in permanent:
        assert not is_network_error(exc), exc
    transient = [
        socket.gaierror(socket.EAI_NONAME, "Name or service not known"),  # DNS
        httpx.ConnectError("[Errno -2] Name or service not known", request=request),
        httpx.ReadError("reset", request=request),
        httpx.WriteTimeout("slow", request=request),
        httpx.PoolTimeout("no connection", request=request),
        httpx.RemoteProtocolError("server disconnected", request=request),
        httpcore.ConnectError("refused"),
        httpcore.ReadTimeout("slow"),
        ConnectionRefusedError(),
    ]
    for exc in transient:
        assert is_network_error(exc), exc

    def chained(outer: BaseException, inner: BaseException, *, cause: bool) -> BaseException:
        if cause:
            outer.__cause__ = inner
        else:
            outer.__context__ = inner
        return outer

    dns = socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
    assert is_network_error(chained(RuntimeError("sdk"), dns, cause=True))  # wrapped DNS failure
    assert is_network_error(chained(RuntimeError("sdk"), httpcore.ReadTimeout("x"), cause=False))
    # A permanent error stops the walk, even when the network appears further down the chain.
    status = httpx.HTTPStatusError("500", request=request, response=response)
    assert not is_network_error(
        chained(status, httpx.ConnectError("x", request=request), cause=True)
    )
    assert not is_network_error(chained(RuntimeError("sdk"), httpx.InvalidURL("x"), cause=True))
    loop = RuntimeError("a")
    loop.__context__ = RuntimeError("b")
    loop.__context__.__context__ = loop  # a cycle terminates
    assert not is_network_error(loop)


def test_google_transport_does_not_retry_permanent_request_errors() -> None:
    import httpx

    for exc in (httpx.InvalidURL("not a url"), httpx.UnsupportedProtocol("ftp://x")):
        transport = GoogleGenAITransport(FakeSdkClient(exc))
        body = complete_request(REQUEST, model_id="m", seed=1, settings=GenerationSettings())
        with pytest.raises(ProviderError) as caught:
            asyncio.run(transport.send(body))
        assert caught.value.kind == "permanent", exc


def test_google_transport_keeps_no_raw_sdk_exception() -> None:
    """A13: the raw SDK exception is neither the cause nor the context of the raised error."""
    import traceback

    secret = "synthetic-secret-value-not-a-key"  # noqa: S105 - synthetic
    raw = RuntimeError(f"upstream said {secret}")
    transport = GoogleGenAITransport(FakeSdkClient(raw), secret=secret)
    body = complete_request(REQUEST, model_id="m", seed=1, settings=GenerationSettings())
    with pytest.raises(ProviderError) as caught:
        asyncio.run(transport.send(body))
    error = caught.value
    assert error.__cause__ is None and error.__context__ is None
    assert secret not in "".join(traceback.format_exception(error)) and "[REDACTED]" in str(error)


def test_the_client_tags_attempts_with_its_token_reservation_and_releases_it(
    tmp_path: Path,
) -> None:
    """I-19: every attempt, retries included, belongs to the episode's reservation."""
    led = QuotaLedger(
        tmp_path / "ledger.json",
        model="gemini-test",
        clock=lambda: NOW,
        daily_cap=20,
        attempt_cap=100,
        retry_cap=10,
        token_ceiling=225_000,
    )
    key = led.reserve_tokens("ep", requests=8, per_request=2_500)
    client = GeminiModelClient(
        model_id="gemini-test",
        task_id="t-test-01",
        trial=2,
        transport=FakeTransport(ProviderError("transient", "503"), OK),
        cache=ResponseCache(tmp_path / "cache"),
        ledger=led,
        pacer=Pacer(rpm=1000),
        token_reservation=key,
        sleep=no_sleep,
    )
    assert asyncio.run(client.generate(REQUEST)).text == "hello"
    attempts = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))["attempts"]
    assert [(a["reservation"], a["planned"], a["tokens"]) for a in attempts] == [
        (key, 2_500, None),  # the failed attempt's size is unknown: counted at the plan
        (key, 2_500, 15),
    ]
    assert client.release_token_reservation() == {"reserved": 20_000, "used": 2_515, "overrun": 0}
