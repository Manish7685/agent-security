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
  request can be measured (I-19).
* **Token admission control (I-19, owner's design of 2026-12-08).** With a ``token_ceiling`` (the
  runner uses 225,000), work is admitted only while the Pacific day's counted tokens plus the
  remaining open reservations plus the new reservation fit under the ceiling. An episode reserves
  ``requests x per_request`` tokens before it starts (``reserve_tokens``); a pair reserves R x
  per_request in the same write as its request reservation (``start_pair``). Each attempt is tagged
  with its reservation and planning figure; it counts at its provider-reported total, or at the
  planning figure while that total is unknown (in flight, or A14: a count unreported and no total),
  never at zero by assumption. ``release_tokens`` (``finish_pair`` for a pair) releases the unused
  part and reports any overrun; an episode is never cut off mid-way for using more than it
  reserved. A reservation left open by a crashed process is reconciled with its recorded attempts
  when the ledger is next opened (a pair's stays while the pair does). This is admission control,
  not a hard cap: a request's size is known only after it is sent, so a day can pass the ceiling,
  and the provider's daily 429 remains the final stop.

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


class TokenAdmissionDeferred(QuotaExhausted):
    """The day's token admission ceiling has no room for this reservation (I-19): defer the work
    to the next Pacific day. Nothing was sent."""


class UnknownTokenUsage(TokenAdmissionDeferred):
    """Fail closed (I-19): today holds an attempt whose provider total is unknown and that has no
    planning figure (recorded before token admission existed), so today's usage cannot be counted.
    Nothing is admitted on this Pacific day; it is never counted as zero."""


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
        token_ceiling: int | None = None,
    ) -> None:
        if min(daily_cap, attempt_cap, retry_cap) < 0:
            raise ValueError("caps must be >= 0")
        if token_ceiling is not None and token_ceiling <= 0:
            raise ValueError("token_ceiling must be > 0")
        self.token_ceiling = token_ceiling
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
        self._tokens: dict[str, dict[str, Any]] = {}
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
                self._tokens = dict(data.get("token_reservations", {}))
            self._reconcile_after_crash()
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

    @staticmethod
    def _counted(attempt: dict[str, Any]) -> int:
        """Provider total when known, else the attempt's planning figure (unknown is not zero)."""
        if attempt["tokens"] is not None:
            return int(attempt["tokens"])
        return int(attempt.get("planned") or 0)

    @property
    def tokens_counted_today(self) -> int:
        """Today's tokens for admission: reported totals, planning figures where unknown.

        With a token ceiling, an attempt of today with neither a reported total nor a planning
        figure raises ``UnknownTokenUsage`` instead of being counted as zero (fail closed)."""
        today = quota_day(self._now())
        todays = [a for a in self._attempts if quota_day(datetime.fromisoformat(a["at"])) == today]
        if self.token_ceiling is not None:
            unknown = sum(1 for a in todays if a["tokens"] is None and a.get("planned") is None)
            if unknown:
                raise UnknownTokenUsage(
                    f"token admission: {unknown} attempt(s) of today have no reported total and "
                    "no planning figure, so today's tokens cannot be counted; nothing is admitted "
                    "until the next Pacific day"
                )
        return sum(self._counted(a) for a in todays)

    def reservation_use(self, key: str) -> int:
        """Tokens counted so far against reservation ``key``."""
        return sum(self._counted(a) for a in self._attempts if a.get("reservation") == key)

    @property
    def tokens_reserved_open(self) -> int:
        """Unused part of every open reservation."""
        return sum(
            max(0, r["tokens"] - self.reservation_use(key))
            for key, r in self._tokens.items()
            if r["status"] == "open"
        )

    def token_admission_problem(self, tokens: int) -> str | None:
        """Why ``tokens`` more cannot be reserved today, or None (always None without a ceiling)."""
        if tokens < 0:
            raise ValueError("tokens must be >= 0")
        if self.token_ceiling is None:
            return None
        committed = self.tokens_counted_today + self.tokens_reserved_open
        if committed + tokens > self.token_ceiling:
            return (
                f"token admission: {committed} counted or reserved today + {tokens} "
                f"> ceiling {self.token_ceiling}"
            )
        return None

    def reservation(self, key: str) -> dict[str, Any]:
        return dict(self._tokens[key])

    @property
    def active_pair(self) -> str | None:
        return next(iter(self._pairs), None)

    def pair_use(self, pair_id: str) -> tuple[int, int]:
        """(attempts, retries) recorded for a pair, counted from the attempts themselves."""
        mine = [a for a in self._attempts if a["pair"] == pair_id]
        return len(mine), sum(1 for a in mine if a["retry"])

    def pair_exhausted(self, pair_id: str) -> bool:
        """Whether the reserved pair has used all of R or all of A (section 5.3, incomplete)."""
        pair = self._pairs[pair_id]
        attempts, retries = self.pair_use(pair_id)
        out_of_retries = pair["retries"] > 0 and retries >= pair["retries"]
        return bool(attempts >= pair["reserve"] or out_of_retries)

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
        self,
        reserve: int,
        retries: int,
        *,
        rpm: int,
        margin_s: float = 120.0,
        tokens_per_request: int | None = None,
    ) -> str | None:
        """Why a pair of ``reserve`` attempts (``retries`` of them retries) cannot start now."""
        if not 0 <= retries <= reserve:
            raise ValueError("need 0 <= A <= R")
        if self.token_ceiling is not None and tokens_per_request is None:
            raise ValueError("a token-controlled ledger needs the pair's tokens per request")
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
        if tokens_per_request is not None:
            return self.token_admission_problem(reserve * tokens_per_request)
        return None

    def start_pair(
        self,
        pair_id: str,
        reserve: int,
        retries: int,
        *,
        rpm: int,
        margin_s: float = 120.0,
        tokens_per_request: int | None = None,
    ) -> None:
        """Reserve R attempts, A of them retries, and (with a token ceiling) R x tokens_per_request
        tokens, all in one write."""
        self._open()
        problem = self.pair_start_problem(
            reserve, retries, rpm=rpm, margin_s=margin_s, tokens_per_request=tokens_per_request
        )
        if problem is not None:
            error = (
                TokenAdmissionDeferred if problem.startswith("token admission") else QuotaExhausted
            )
            raise error(f"pair {pair_id} deferred: {problem}")
        if any(a["pair"] == pair_id for a in self._attempts):
            raise ValueError("a pair id is used once")
        pair: dict[str, Any] = {
            "reserve": reserve,
            "retries": retries,
            "at": self._now().isoformat(),
        }
        if tokens_per_request is not None:
            key = self._new_token_key(f"pair:{pair_id}")
            self._tokens[key] = self._token_record(reserve, tokens_per_request)
            pair["token_reservation"] = key
        self._pairs[pair_id] = pair
        self._save()

    def finish_pair(self, pair_id: str) -> int:
        """Release the reservation (unused attempts, retries and tokens return to the day) and
        return the pair's token overrun (0 when it stayed within its reservation)."""
        self._open()
        if pair_id not in self._pairs:
            raise KeyError(pair_id)
        key = self._pairs.pop(pair_id).get("token_reservation")
        overrun = self._close_reservation(key, "released") if key is not None else 0
        self._save()
        return overrun

    # --- token reservations (I-19) ----------------------------------------------------------------

    def _is_pair_key(self, key: str) -> bool:
        return any(p.get("token_reservation") == key for p in self._pairs.values())

    def _new_token_key(self, label: str) -> str:
        n = sum(1 for key in self._tokens if key.rsplit("#", 1)[0] == label)
        return f"{label}#{n + 1}"

    def _token_record(self, requests: int, per_request: int) -> dict[str, Any]:
        if requests < 1 or per_request < 1:
            raise ValueError("requests and per_request must be >= 1")
        return {
            "tokens": requests * per_request,
            "per_request": per_request,
            "at": self._now().isoformat(),
            "status": "open",
            "used": None,
            "overrun": None,
        }

    def reserve_tokens(self, label: str, *, requests: int, per_request: int) -> str:
        """Admit work of at most ``requests`` requests at ``per_request`` planned tokens each and
        return its reservation key; raise ``TokenAdmissionDeferred`` if today has no room."""
        self._open()
        self._stopped()
        if self.token_ceiling is None:
            raise ValueError("this ledger has no token ceiling")
        problem = self.token_admission_problem(requests * per_request)
        if problem is not None:
            raise TokenAdmissionDeferred(f"{label} deferred: {problem}")
        key = self._new_token_key(label)
        self._tokens[key] = self._token_record(requests, per_request)
        self._save()
        return key

    def _close_reservation(self, key: str, status: str) -> int:
        record = self._tokens[key]
        if record["status"] != "open":
            raise ValueError(f"reservation {key} is already {record['status']}")
        used = self.reservation_use(key)
        overrun = max(0, used - int(record["tokens"]))
        record.update(status=status, used=used, overrun=overrun)
        return overrun

    def release_tokens(self, key: str) -> int:
        """Release the unused part of reservation ``key`` and return its overrun (tokens counted
        beyond what it reserved; 0 if none). The overrun stays counted for the day."""
        self._open()
        if key not in self._tokens:
            raise KeyError(key)
        if any(p.get("token_reservation") == key for p in self._pairs.values()):
            raise ValueError("a pair's token reservation is released by finish_pair")
        overrun = self._close_reservation(key, "released")
        self._save()
        return overrun

    def _reconcile_after_crash(self) -> None:
        """A reservation still open when the ledger is opened belongs to a process that ended
        without releasing it (only one process holds the ledger). Its recorded attempts stay
        counted; its unused part is released. A pair's stays open while the pair is reserved."""
        pair_keys = {p.get("token_reservation") for p in self._pairs.values()}
        stale = [
            key for key, r in self._tokens.items() if r["status"] == "open" and key not in pair_keys
        ]
        for key in stale:
            self._close_reservation(key, "reconciled_after_crash")
        if stale:
            self._save()

    # --- attempts ---------------------------------------------------------------------------------

    def begin_attempt(
        self, *, retry: bool, pair_id: str | None, reservation: str | None = None
    ) -> int:
        """Record one attempt before it is sent and return its index; raise if it must not go.

        With a token ceiling every attempt belongs to an open token reservation: ``reservation``,
        or the pair's own. The attempt is not refused for passing its reservation (I-19: no
        episode is cut off mid-way); the overrun is reported when the reservation is released."""
        self._open()
        self._stopped()
        pair_key = self._pairs[pair_id].get("token_reservation") if pair_id in self._pairs else None
        if reservation is None:
            reservation = pair_key
        elif reservation != pair_key and (pair_id is not None or self._is_pair_key(reservation)):
            # A pair's attempts draw only on the pair's reservation, and it only on them.
            raise ValueError(f"token reservation {reservation} does not belong to pair {pair_id}")
        if reservation is not None:
            record = self._tokens.get(reservation)
            if record is None or record["status"] != "open":
                raise ValueError(f"token reservation {reservation} is not open")
        elif self.token_ceiling is not None:
            raise ValueError("a token-controlled ledger needs a token reservation per attempt")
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
        attempt: dict[str, Any] = {
            "at": self._now().isoformat(),
            "budget": self.budget,
            "retry": retry,
            "pair": pair_id,
            "tokens": None,
        }
        if reservation is not None:
            attempt |= {
                "reservation": reservation,
                "planned": self._tokens[reservation]["per_request"],
            }
        self._attempts.append(attempt)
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
                **({"token_reservations": self._tokens} if self._tokens else {}),
            },
        )
