"""The quota ledger, one per model (design section 7.4; amendment A11). Spending limit: zero.

Adapted from SQL's ledger (``text2sql.generate.quota``, read, not imported): a small JSON file,
written atomically after every change, that records every request *attempt* before it is sent
(retries use quota too), summed per Pacific calendar day ("Requests per day quotas reset at
midnight Pacific time"). On top of SQL's design it adds what section 7.4 requires:

* **Pair reservation.** ``start_pair`` reserves R attempts, of which at most A retries, in one
  write, only if the day's cap minus what is used leaves R, the retry allowance leaves A, the
  attempt ceiling leaves R, no other pair is active, and the time left before Pacific midnight
  exceeds R requests at the paced rate plus a margin. Only that pair's attempts draw on it;
  attempts outside a pair are refused while it is active. ``finish_pair`` releases it. A pair's use
  is counted from its recorded attempts, so after a crash the reservation stays and its use is
  exact; it is released only by ``finish_pair`` once reconciled.
* **Budgets.** One file per model holds every attempt, so the day's cap counts them all; each
  attempt is tagged with its budget (for example ``main`` for the 3,111, or a development
  budget), and ``attempt_cap`` and ``retry_cap`` (3,111 and 334, or 200 and 40) count only the
  attempts of the ledger's own budget (A12).
* **Stops.** A provider daily 429 blocks until the next Pacific midnight; a billing signal blocks
  forever (only a person can clear it, by editing the file).
* **Tokens.** Each attempt's provider-reported token total is stored when known, so tokens per
  request can be measured (I-19). No token budget is enforced: I-19 is the owner's decision.

No API key and no request content is ever stored.

**One process at a time (A13).** A ledger holds an exclusive OS lock on ``<ledger>.lock`` from
construction until ``close()`` (or process exit, which releases it even after a crash), and reads
the file only when it is opened. A second ledger on the same file, in this or another process,
fails with ``LedgerInUse`` instead of silently overwriting the first one's attempts.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import IO, Any, Final, Self
from zoneinfo import ZoneInfo

from agent_harness.llm.errors import BillingStop, QuotaExhausted, ReservationExhausted


@cache
def pacific() -> ZoneInfo:
    """Loaded on first use: on Windows the zone data comes from the ``gemini`` extra's tzdata."""
    return ZoneInfo("America/Los_Angeles")


LEDGER_FORMAT: Final = "agent-harness/quota-ledger/v1"


class LedgerInUse(RuntimeError):
    """Another ledger, in this process or another, has this file open."""


class LedgerClosed(RuntimeError):
    """The ledger was closed: its lock is released, so it must not change the file any more."""


def _lock(path: Path) -> IO[bytes]:
    """Exclusive, non-blocking lock released by the OS when the process ends."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise LedgerInUse(f"{path} is held by another ledger; run one process at a time") from None
    return handle


def quota_day(now: datetime) -> str:
    """The Gemini quota day (Pacific calendar date) of an aware datetime."""
    return now.astimezone(pacific()).date().isoformat()


def next_pacific_midnight(now: datetime) -> datetime:
    local = now.astimezone(pacific())
    midnight = datetime(local.year, local.month, local.day, tzinfo=pacific()) + timedelta(days=1)
    return midnight.astimezone(UTC)


def write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, indent=1, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class QuotaLedger:
    def __init__(
        self,
        path: Path,
        *,
        model: str,
        daily_cap: int,
        attempt_cap: int,
        retry_cap: int,
        budget: str = "main",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if min(daily_cap, attempt_cap, retry_cap) < 0:
            raise ValueError("caps must be >= 0")
        self.path = path
        self.model = model
        self.daily_cap = daily_cap
        self.attempt_cap = attempt_cap
        self.retry_cap = retry_cap
        self.budget = budget
        self._clock = clock or (lambda: datetime.now(UTC))
        self._attempts: list[dict[str, Any]] = []
        self._pairs: dict[str, dict[str, Any]] = {}
        self._exhausted_until: str | None = None
        self._billing_stop: str | None = None
        self._lock: IO[bytes] | None = _lock(path.with_name(path.name + ".lock"))
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("format") != LEDGER_FORMAT or data.get("model") != model:
                    raise ValueError("this ledger file belongs to another format or model")
                self._attempts = list(data["attempts"])
                self._pairs = dict(data["pairs"])
                self._exhausted_until = data["exhausted_until"]
                self._billing_stop = data["billing_stop"]
        except BaseException:
            self.close()
            raise

    def _open(self) -> None:
        if self._lock is None:
            raise LedgerClosed(f"{self.path}: the ledger is closed")

    def close(self) -> None:
        """Release the lock. Every later change (attempt, tokens, stop, pair) raises
        ``LedgerClosed``, since another process may hold the file by then."""
        if self._lock is not None:
            self._lock.close()
            self._lock = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- reading ----------------------------------------------------------------------------------

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("the clock must return an aware datetime")
        return now

    @property
    def used_today(self) -> int:
        today = quota_day(self._now())
        return sum(1 for a in self._attempts if quota_day(datetime.fromisoformat(a["at"])) == today)

    def _mine(self) -> list[dict[str, Any]]:
        return [a for a in self._attempts if a["budget"] == self.budget]

    @property
    def attempts_total(self) -> int:
        """Attempts of this ledger's budget (the day's cap counts every budget)."""
        return len(self._mine())

    @property
    def retries_total(self) -> int:
        return sum(1 for a in self._mine() if a["retry"])

    @property
    def tokens_today(self) -> int:
        today = quota_day(self._now())
        return sum(
            a["tokens"] or 0
            for a in self._attempts
            if quota_day(datetime.fromisoformat(a["at"])) == today
        )

    @property
    def active_pair(self) -> str | None:
        return next(iter(self._pairs), None)

    def pair_use(self, pair_id: str) -> tuple[int, int]:
        """(attempts, retries) recorded for a pair, counted from the attempts themselves."""
        mine = [a for a in self._attempts if a["pair"] == pair_id]
        return len(mine), sum(1 for a in mine if a["retry"])

    def token_counts(self) -> list[int]:
        """Provider-reported tokens of every attempt that has them (I-19 measurement)."""
        return [a["tokens"] for a in self._attempts if a["tokens"] is not None]

    def _stopped(self) -> None:
        if self._billing_stop is not None:
            raise BillingStop(f"billing signal recorded at {self._billing_stop}")
        if self._exhausted_until is not None and self._now() < datetime.fromisoformat(
            self._exhausted_until
        ):
            raise QuotaExhausted(f"provider daily quota exhausted until {self._exhausted_until}")

    # --- pairs ------------------------------------------------------------------------------------

    def pair_start_problem(
        self, reserve: int, retries: int, *, rpm: int, margin_s: float = 120.0
    ) -> str | None:
        """Why a pair of ``reserve`` attempts (``retries`` of them retries) cannot start now."""
        if not 0 <= retries <= reserve:
            raise ValueError("need 0 <= A <= R")
        try:
            self._stopped()
        except (BillingStop, QuotaExhausted) as exc:
            return str(exc)
        if self._pairs:
            return f"pair {self.active_pair} is still reserved"
        if self.daily_cap - self.used_today < reserve:
            return f"today's cap leaves {self.daily_cap - self.used_today} < R = {reserve}"
        if self.retries_total + retries > self.retry_cap:
            return f"retry allowance leaves {self.retry_cap - self.retries_total} < A = {retries}"
        if self.attempts_total + reserve > self.attempt_cap:
            return (
                f"attempt ceiling leaves {self.attempt_cap - self.attempts_total} < R = {reserve}"
            )
        now = self._now()
        needed = timedelta(seconds=reserve * 60.0 / rpm + margin_s)
        if next_pacific_midnight(now) - now <= needed:
            return "not enough time before the Pacific-midnight reset"
        return None

    def start_pair(
        self, pair_id: str, reserve: int, retries: int, *, rpm: int, margin_s: float = 120.0
    ) -> None:
        self._open()
        problem = self.pair_start_problem(reserve, retries, rpm=rpm, margin_s=margin_s)
        if problem is not None:
            raise QuotaExhausted(f"pair {pair_id} deferred: {problem}")
        if any(a["pair"] == pair_id for a in self._attempts):
            raise ValueError("a pair id is used once")
        self._pairs[pair_id] = {
            "reserve": reserve,
            "retries": retries,
            "at": self._now().isoformat(),
        }
        self._save()

    def finish_pair(self, pair_id: str) -> None:
        """Release the reservation (unused attempts and retries return to the day)."""
        self._open()
        if pair_id not in self._pairs:
            raise KeyError(pair_id)
        del self._pairs[pair_id]
        self._save()

    # --- attempts ---------------------------------------------------------------------------------

    def begin_attempt(self, *, retry: bool, pair_id: str | None) -> int:
        """Record one attempt before it is sent and return its index; raise if it must not go."""
        self._open()
        self._stopped()
        if pair_id is None:
            if self._pairs:
                raise QuotaExhausted("no attempt outside a pair while a pair is reserved")
            if self.used_today >= self.daily_cap:
                raise QuotaExhausted(f"daily cap of {self.daily_cap} used")
            if retry and self.retries_total >= self.retry_cap:
                raise ReservationExhausted("the retry allowance is used up")
        else:
            pair = self._pairs.get(pair_id)
            if pair is None:
                raise ValueError(f"pair {pair_id} is not reserved")
            attempts, retries = self.pair_use(pair_id)
            if attempts >= pair["reserve"]:
                raise ReservationExhausted(f"pair {pair_id} used its R = {pair['reserve']}")
            if retry and retries >= pair["retries"]:
                raise ReservationExhausted(f"pair {pair_id} used its A = {pair['retries']}")
        if self.attempts_total >= self.attempt_cap:
            raise QuotaExhausted(f"attempt ceiling of {self.attempt_cap} reached")
        self._attempts.append(
            {
                "at": self._now().isoformat(),
                "budget": self.budget,
                "retry": retry,
                "pair": pair_id,
                "tokens": None,
            }
        )
        self._save()
        return len(self._attempts) - 1

    def set_tokens(self, index: int, tokens: int) -> None:
        self._open()
        if tokens < 0:
            raise ValueError("tokens must be >= 0")
        self._attempts[index]["tokens"] = tokens
        self._save()

    def mark_exhausted(self) -> None:
        """The provider reported the daily quota used up: block until the next Pacific midnight."""
        self._open()
        self._exhausted_until = next_pacific_midnight(self._now()).isoformat()
        self._save()

    def mark_billing(self) -> None:
        self._open()
        self._billing_stop = self._now().isoformat()
        self._save()

    def _save(self) -> None:
        self._open()
        write_json_atomic(
            self.path,
            {
                "format": LEDGER_FORMAT,
                "model": self.model,
                "daily_cap": self.daily_cap,
                "attempt_cap": self.attempt_cap,
                "retry_cap": self.retry_cap,
                "exhausted_until": self._exhausted_until,
                "billing_stop": self._billing_stop,
                "pairs": self._pairs,
                "attempts": self._attempts,
            },
        )
