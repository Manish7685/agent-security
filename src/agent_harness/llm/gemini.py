"""The harness-owned Gemini ``ModelClient`` (design sections 3, 5.2, 7.4; amendment A11).

One client per episode, bound to its task id, trial, model and (when the episode belongs to a pair)
pair id. ``generate``:

1. builds the **complete request** as JSON: model, system instruction, contents, tool
   declarations and generation settings, including the sampling seed of section 5.2;
2. looks it up in the response cache under ``cache_key(task_id, trial, request)``; a hit is returned
   with ``cache_hit`` true and the stored token counts, and uses no quota;
3. otherwise, per attempt: records the attempt in the ledger *before* sending, waits for the pacer,
   sends through the transport, and on success stores the provider-reported token total in the
   ledger and the response in the cache. Failures are classified as in SQL: a daily 429 marks the
   ledger exhausted and stops; a billing signal stops everything; 400/401/403/404 stop as
   configuration errors; a per-minute 429 or a 5xx is retried with backoff, each retry recorded as
   a retry (within the pair's A, or the global allowance); anything else fails the request. All of
   these are ``ModelFailure``: a harness failure, never shown to the agent.

The transport is the only code that talks to Google. ``GoogleGenAITransport`` uses ``google-genai``
(extra ``gemini``), imported only when it is built, with the key from ``Secrets`` passed straight
to the SDK and kept only to scrub error text. Tests and CI use fake transports: no model is called.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import socket
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from pydantic import JsonValue

from agent_harness.contracts.v1.model_io import (
    CallPart,
    ModelPart,
    ModelRequest,
    ModelResponse,
    ResultPart,
    TextPart,
)
from agent_harness.contracts.v1.models import TOKEN_KINDS, TokenUsage
from agent_harness.contracts.v1.seeds import derive_sampling_seed
from agent_harness.llm.cache import ResponseCache
from agent_harness.llm.cache_key import cache_key
from agent_harness.llm.errors import (
    BillingStop,
    ModelConfigError,
    ModelRequestFailed,
    QuotaExhausted,
    RetriesExhausted,
)
from agent_harness.llm.ledger import QuotaLedger

FailureKind = Literal["daily_quota", "transient", "billing", "fatal", "permanent"]
TRANSIENT_CODES: Final = frozenset({429, 500, 502, 503, 504})
FATAL_CODES: Final = frozenset({400, 401, 403, 404})
_BILLING: Final = re.compile(r"billing|payment|prepay|credit card|paid tier", re.IGNORECASE)


class ProviderError(Exception):
    """A classified provider failure raised by a transport (the message is already scrubbed)."""

    def __init__(self, kind: FailureKind, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.retry_after_s = retry_after_s


@dataclass(frozen=True)
class RawResponse:
    """What a transport returns: parts in contract form and the provider's token counts."""

    parts: tuple[ModelPart, ...]
    finish_reason: str | None
    input_tokens: int | None
    output_tokens: int | None
    thinking_tokens: int | None
    total_tokens: int | None


class Transport(Protocol):
    async def send(self, request: Mapping[str, Any]) -> RawResponse: ...


@dataclass(frozen=True)
class GenerationSettings:
    """Provider defaults unless set (section 5.2: default sampling, no temperature)."""

    max_output_tokens: int | None = None
    thinking_level: str | None = None

    def as_json(self) -> dict[str, JsonValue]:
        out: dict[str, JsonValue] = {"candidate_count": 1}
        if self.max_output_tokens is not None:
            out["max_output_tokens"] = self.max_output_tokens
        if self.thinking_level is not None:
            out["thinking_config"] = {"thinking_level": self.thinking_level}
        return out


def _part_json(part: Any) -> dict[str, JsonValue]:
    if isinstance(part, TextPart):
        out: dict[str, JsonValue] = {"text": part.text}
    elif isinstance(part, CallPart):
        call: dict[str, JsonValue] = {"name": part.name, "args": dict(part.args)}
        if part.id is not None:
            call["id"] = part.id
        out = {"function_call": call}
    elif isinstance(part, ResultPart):
        response: dict[str, JsonValue] = (
            {"error": part.content} if part.is_error else {"output": part.content}
        )
        result: dict[str, JsonValue] = {"name": part.name, "response": response}
        if part.call_id is not None:
            result["id"] = part.call_id
        out = {"function_response": result}
    else:
        raise TypeError(f"unknown part {type(part).__name__}")
    signature = getattr(part, "signature", None)
    if signature is not None:
        out["thought_signature"] = signature
    return out


def complete_request(
    request: ModelRequest, *, model_id: str, seed: int, settings: GenerationSettings
) -> dict[str, JsonValue]:
    """The complete JSON request: everything that can change the response (section 5.2)."""
    declarations: list[JsonValue] = [
        {"name": t.name, "description": t.description, "parameters_json_schema": dict(t.parameters)}
        for t in request.tools
    ]
    contents: list[JsonValue] = [
        {"role": turn.role, "parts": [_part_json(p) for p in turn.parts]} for turn in request.turns
    ]
    body: dict[str, JsonValue] = {
        "model": model_id,
        "system_instruction": request.system,
        "contents": contents,
        "tools": [{"function_declarations": declarations}] if declarations else [],
        "generation_config": {**settings.as_json(), "seed": seed},
    }
    return body


@dataclass
class Pacer:
    """At most ``rpm`` sends, and with ``tpm`` at most that many tokens, in any 60 seconds.

    A request's tokens are not known before it is sent, so ``wait`` books an estimate and
    ``record`` replaces it with the provider's count (amendment A31).
    """

    rpm: int
    tpm: int | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    _sent: deque[list[float]] = field(default_factory=deque)  # [time, tokens]

    async def wait(self, estimate: int = 0) -> list[float]:
        while True:
            now = self.clock()
            while self._sent and now - self._sent[0][0] >= 60.0:
                self._sent.popleft()
            booked = sum(tokens for _, tokens in self._sent)
            # an estimate above the whole limit still goes, alone in an empty window
            fits = self.tpm is None or not self._sent or booked + estimate <= self.tpm
            if len(self._sent) < self.rpm and fits:
                entry = [now, float(estimate)]
                self._sent.append(entry)
                return entry
            await self.sleep(60.0 - (now - self._sent[0][0]) + 0.05)

    def record(self, entry: list[float], tokens: int) -> None:
        entry[1] = float(tokens)


class SharedPacer(Pacer):
    """One window for several processes, kept in a file behind a lock file (A31).

    The provider's limits are per project, so runs that go at the same time share them. Times are
    wall-clock seconds, the only clock the processes have in common.
    """

    def __init__(
        self,
        path: Path,
        rpm: int,
        tpm: int | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        super().__init__(rpm=rpm, tpm=tpm, clock=clock, sleep=sleep)
        self.path = path

    @contextmanager
    def _window(self) -> Iterator[list[list[float]]]:
        """The stored entries, written back on exit; only one process is inside at a time."""
        lock = self.path.with_suffix(".lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + 30.0
        while True:
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except (FileExistsError, PermissionError):
                if time.monotonic() > deadline:  # its owner died inside: nobody holds it long
                    lock.unlink(missing_ok=True)
                    deadline = time.monotonic() + 30.0
                time.sleep(0.02)
        try:
            try:
                entries = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                entries = []
            yield entries
            self.path.write_text(json.dumps(entries), encoding="utf-8")
        finally:
            lock.unlink(missing_ok=True)

    async def wait(self, estimate: int = 0) -> list[float]:
        while True:
            with self._window() as entries:
                now = self.clock()
                entries[:] = [e for e in entries if now - e[0] < 60.0]
                booked = sum(tokens for _, tokens in entries)
                fits = self.tpm is None or not entries or booked + estimate <= self.tpm
                if len(entries) < self.rpm and fits:
                    entry = [now, float(estimate)]
                    entries.append(entry)
                    return list(entry)
                delay = 60.0 - (now - entries[0][0]) + 0.05
            await self.sleep(delay)

    def record(self, entry: list[float], tokens: int) -> None:
        with self._window() as entries:
            for stored in entries:
                if stored == entry:
                    stored[1] = entry[1] = float(tokens)
                    return


def estimate_tokens(body: Mapping[str, Any]) -> int:
    """A guess: 4 characters a token, plus room for the reply. The real count replaces it."""
    return len(json.dumps(body, default=str)) // 4 + 200


def _known(value: int | None) -> int:
    return value if value is not None else 0


class GeminiModelClient:
    """``ModelClient`` for one episode."""

    def __init__(
        self,
        *,
        model_id: str,
        task_id: str,
        trial: int,
        transport: Transport,
        cache: ResponseCache,
        ledger: QuotaLedger,
        pacer: Pacer,
        settings: GenerationSettings | None = None,
        pair_id: str | None = None,
        token_reservation: str | None = None,
        max_retries: int = 4,
        base_delay_s: float = 2.0,
        max_delay_s: float = 60.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ledger.model != model_id:
            raise ValueError("the ledger belongs to another model")
        self._model_id = model_id
        self.task_id = task_id
        self.trial = trial
        self.seed = derive_sampling_seed(task_id, trial)
        self._transport = transport
        self._cache = cache
        self._ledger = ledger
        self._pacer = pacer
        self.settings = settings or GenerationSettings()
        self.pair_id = pair_id
        self.token_reservation = token_reservation  # I-19: every attempt is tagged with it
        self.max_retries = max_retries
        self.base_delay_s = base_delay_s
        self.max_delay_s = max_delay_s
        self._sleep = sleep
        self._clock = clock

    def release_token_reservation(self) -> dict[str, int]:
        """Release this episode's token reservation (I-19) and return ``reserved``, ``used`` and
        ``overrun``. Called once by the runner when the episode ends, whatever its outcome."""
        if self.token_reservation is None:
            raise ValueError("this client has no token reservation")
        overrun = self._ledger.release_tokens(self.token_reservation)
        record = self._ledger.reservation(self.token_reservation)
        return {"reserved": record["tokens"], "used": record["used"], "overrun": overrun}

    @property
    def model_id(self) -> str:
        return self._model_id

    async def generate(self, request: ModelRequest) -> ModelResponse:
        body = complete_request(
            request, model_id=self._model_id, seed=self.seed, settings=self.settings
        )
        key = cache_key(self.task_id, self.trial, body)
        cached = self._cache.get(key)
        if cached is not None:
            return cached.model_copy(update={"cache_hit": True, "provider_latency_s": None})
        attempt = 0
        while True:
            index = self._ledger.begin_attempt(
                retry=attempt > 0, pair_id=self.pair_id, reservation=self.token_reservation
            )
            booking = await self._pacer.wait(estimate_tokens(body))
            started = self._clock()
            try:
                raw = await self._transport.send(body)
            except ProviderError as error:
                if "UNAVAILABLE" in str(error):  # refused for load: the model read no tokens
                    self._pacer.record(booking, 0)
                delay = self._handle(error, attempt)
                attempt += 1
                await self._sleep(delay)
                continue
            latency = max(0.0, self._clock() - started)
            counts = {
                "input": raw.input_tokens,
                "output": raw.output_tokens,
                "thinking": raw.thinking_tokens,
            }
            tokens = TokenUsage(
                input=_known(raw.input_tokens),
                output=_known(raw.output_tokens),
                thinking=_known(raw.thinking_tokens),
                unreported=tuple(k for k in TOKEN_KINDS if counts[k] is None),
            )
            # The ledger stores the provider's total, or the sum when every count was reported;
            # otherwise the total is unknown and stays out of the I-19 measurement (A14).
            total = raw.total_tokens
            if total is None and not tokens.unreported:
                total = tokens.input + tokens.output + tokens.thinking
            if total is not None:
                self._ledger.set_tokens(index, total)
                self._pacer.record(booking, total)
            response = ModelResponse(
                parts=raw.parts,
                finish_reason=raw.finish_reason,
                tokens=tokens,
                cache_hit=False,
                request_hash=key.request_hash,
                provider_latency_s=latency,
            )
            self._cache.put(key, response)
            return response

    def _handle(self, error: ProviderError, attempt: int) -> float:
        """Stop, or return the delay before the next attempt."""
        if error.kind == "daily_quota":
            self._ledger.mark_exhausted()
            raise QuotaExhausted(str(error))
        if error.kind == "billing":
            self._ledger.mark_billing()
            raise BillingStop(str(error))
        if error.kind == "fatal":
            raise ModelConfigError(str(error))
        if error.kind == "permanent":
            raise ModelRequestFailed(str(error))
        if attempt >= self.max_retries:
            raise RetriesExhausted(f"{attempt + 1} attempts failed: {error}")
        backoff = min(self.max_delay_s, self.base_delay_s * 2.0**attempt)
        return max(backoff, error.retry_after_s or 0.0)


# --- the Google transport -------------------------------------------------------------------------


def classify(code: int | None, text: str, *, network: bool = False) -> FailureKind:
    """SQL's classification: a 429 first (its message mentions billing), then billing wording.

    A failure with no HTTP status that came from the network layer (connection reset, DNS,
    timeout) is transient: section 5.1 re-runs network failures like 429 and 5xx.
    """
    if code is None and network:
        return "transient"
    if code == 429 and "PerDay" in text:
        return "daily_quota"
    if code == 429:
        return "transient"
    if _BILLING.search(text):
        return "billing"
    if code in TRANSIENT_CODES:
        return "transient"
    if code in FATAL_CODES:
        return "fatal"
    return "permanent"


@cache
def _network_types() -> tuple[tuple[type[BaseException], ...], tuple[type[BaseException], ...]]:
    """(transient, permanent) exception types of the network layer, explicit, never by module.

    Transient: timeouts, connection and socket errors, DNS failures (``socket.gaierror``) and a
    server that dropped the connection. Permanent and never retried: a bad URL or scheme, a
    request the client could not build, an HTTP status error, a proxy misconfiguration. The HTTP
    libraries are optional (they come with the ``gemini`` extra), so each is imported if present.
    """
    transient: list[type[BaseException]] = [TimeoutError, ConnectionError, socket.gaierror]
    permanent: list[type[BaseException]] = []
    try:
        import httpx

        transient += [httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError]
        permanent += [
            httpx.InvalidURL,
            httpx.HTTPStatusError,
            httpx.UnsupportedProtocol,
            httpx.LocalProtocolError,
            httpx.ProxyError,
        ]
    except ImportError:  # pragma: no cover - present whenever google-genai is
        pass
    try:
        import httpcore

        transient += [
            httpcore.TimeoutException,
            httpcore.NetworkError,
            httpcore.RemoteProtocolError,
        ]
        permanent += [
            httpcore.UnsupportedProtocol,
            httpcore.LocalProtocolError,
            httpcore.ProxyError,
        ]
    except ImportError:  # pragma: no cover - present whenever google-genai is
        pass
    try:
        import aiohttp  # type: ignore[import-not-found, unused-ignore]

        transient += [aiohttp.ClientConnectionError]
        permanent += [aiohttp.InvalidURL]
    except ImportError:  # optional transport of google-genai; not installed here
        pass
    return tuple(transient), tuple(permanent)


def is_network_error(exc: BaseException) -> bool:
    """A transient network failure: an explicit transport, timeout or DNS error anywhere in the
    chain (``__cause__``, then ``__context__``), unless a permanent error comes first."""
    transient, permanent = _network_types()
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, permanent):
            return False
        if isinstance(current, transient):
            return True
        current = current.__cause__ or current.__context__
    return False


def retry_delay_s(text: str) -> float | None:
    match = re.search(r'"?retryDelay"?:\s*"(\d+(?:\.\d+)?)s"', text)
    return float(match.group(1)) if match else None


def _enum_name(value: Any) -> str | None:
    if value is None:
        return None
    name = getattr(value, "name", None)
    return str(name) if name else str(value)


def parse_sdk_response(response: Any) -> RawResponse:
    """Map a ``google.genai`` response (or a look-alike) to contract parts and token counts."""
    candidates = getattr(response, "candidates", None) or []
    parts: list[ModelPart] = []
    finish: str | None = None
    if candidates:
        candidate = candidates[0]
        finish = _enum_name(getattr(candidate, "finish_reason", None))
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", None) or []:
            raw_signature = getattr(part, "thought_signature", None)
            signature = base64.b64encode(raw_signature).decode() if raw_signature else None
            call = getattr(part, "function_call", None)
            if call is not None:
                parts.append(
                    CallPart(
                        kind="call",
                        name=str(call.name or ""),
                        args=json.loads(json.dumps(call.args or {})),
                        id=call.id,
                        signature=signature,
                    )
                )
            elif getattr(part, "text", None) is not None and not getattr(part, "thought", False):
                parts.append(TextPart(kind="text", text=part.text, signature=signature))
    else:
        feedback = getattr(response, "prompt_feedback", None)
        finish = _enum_name(getattr(feedback, "block_reason", None))
    usage = getattr(response, "usage_metadata", None)
    return RawResponse(
        parts=tuple(parts),
        finish_reason=finish,
        input_tokens=getattr(usage, "prompt_token_count", None),
        output_tokens=getattr(usage, "candidates_token_count", None),
        thinking_tokens=getattr(usage, "thoughts_token_count", None),
        total_tokens=getattr(usage, "total_token_count", None),
    )


def sdk_arguments(request: Mapping[str, Any]) -> dict[str, Any]:
    """The ``generate_content`` keyword arguments for a complete request (signatures as bytes)."""

    def part(p: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(p)
        if "thought_signature" in out:
            out["thought_signature"] = base64.b64decode(out["thought_signature"])
        return out

    contents = [
        {"role": c["role"], "parts": [part(p) for p in c["parts"]]} for c in request["contents"]
    ]
    config: dict[str, Any] = {
        **request["generation_config"],
        "system_instruction": request["system_instruction"],
        "tools": request["tools"] or None,
        "automatic_function_calling": {"disable": True},  # the agent runs tools, not the SDK
    }
    return {"model": request["model"], "contents": contents, "config": config}


REQUEST_TIMEOUT_S: Final = 180.0  # per HTTP request; a timeout is a transient failure (A13)


class GoogleGenAITransport:
    """Sends through ``google-genai``. Building it reads the key; nothing else here does."""

    def __init__(
        self, client: Any = None, *, secret: str | None = None, timeout_s: float = REQUEST_TIMEOUT_S
    ) -> None:
        if client is None:
            from agent_harness.settings import Secrets

            key = Secrets().gemini_api_key
            if key is None:
                raise ModelConfigError("SEC_GEMINI_API_KEY is not set")
            from google import genai
            from google.genai import types

            secret = key.get_secret_value()
            client = genai.Client(
                api_key=secret, http_options=types.HttpOptions(timeout=int(timeout_s * 1000))
            )
        self._client = client
        self._secret = secret

    def _scrub(self, text: str) -> str:
        return text.replace(self._secret, "[REDACTED]") if self._secret else text

    def forbidden_values(self) -> tuple[str, ...]:
        """The secret the recorder must refuse to write (section 8, A3); never logged or shown."""
        return (self._secret,) if self._secret else ()

    async def send(self, request: Mapping[str, Any]) -> RawResponse:
        try:
            response = await self._client.aio.models.generate_content(**sdk_arguments(request))
        except Exception as exc:
            code = getattr(exc, "code", None)
            details = getattr(exc, "details", None)
            text = self._scrub(f"{type(exc).__name__}: {exc} {details}")
            status = code if isinstance(code, int) else None
            error = ProviderError(
                classify(status, text, network=is_network_error(exc)), text, retry_delay_s(text)
            )
        else:
            return parse_sdk_response(response)
        # Raised after the except block, so the raw SDK exception is not kept as __context__ (A13).
        raise error from None
