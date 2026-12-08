"""Quota ledger: Pacific day, attempts before sending, pair reservation, bounds (section 7.4)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_harness.llm.errors import BillingStop, QuotaExhausted, ReservationExhausted
from agent_harness.llm.ledger import (
    LedgerClosed,
    LedgerInUse,
    QuotaLedger,
    next_pacific_midnight,
    quota_day,
)


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


# 2026-12-07 10:00 Pacific (PST, UTC-8) = 18:00 UTC
MORNING = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)


def ledger(tmp_path: Path, clock: Clock, **caps: int) -> QuotaLedger:
    values = {"daily_cap": 20, "attempt_cap": 3111, "retry_cap": 334} | caps
    return QuotaLedger(
        tmp_path / "ledger.json",
        model="m",
        clock=clock,
        daily_cap=values["daily_cap"],
        attempt_cap=values["attempt_cap"],
        retry_cap=values["retry_cap"],
    )


def test_quota_day_follows_pacific_time_and_dst() -> None:
    assert quota_day(datetime(2026, 12, 8, 7, 59, tzinfo=UTC)) == "2026-12-07"  # 23:59 PST
    assert quota_day(datetime(2026, 12, 8, 8, 0, tzinfo=UTC)) == "2026-12-08"
    assert quota_day(datetime(2026, 7, 8, 6, 59, tzinfo=UTC)) == "2026-07-07"  # 23:59 PDT
    assert next_pacific_midnight(MORNING) == datetime(2026, 12, 8, 8, 0, tzinfo=UTC)


def test_attempts_are_recorded_before_sending_and_persist(tmp_path: Path) -> None:
    clock = Clock(MORNING)
    led = ledger(tmp_path, clock)
    i = led.begin_attempt(retry=False, pair_id=None)
    data = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert data["attempts"] == [
        {"at": MORNING.isoformat(), "budget": "main", "retry": False, "pair": None, "tokens": None}
    ]
    led.set_tokens(i, 3200)
    led.close()
    again = ledger(tmp_path, clock)
    assert (again.used_today, again.tokens_today, again.token_counts()) == (1, 3200, [3200])
    clock.at += timedelta(hours=15)  # past Pacific midnight
    assert again.used_today == 0 and again.attempts_total == 1
    assert "key" not in (tmp_path / "ledger.json").read_text(encoding="utf-8").lower()


def test_daily_cap_attempt_ceiling_and_retry_allowance(tmp_path: Path) -> None:
    led = ledger(tmp_path, Clock(MORNING), daily_cap=2, attempt_cap=3, retry_cap=1)
    led.begin_attempt(retry=False, pair_id=None)
    led.begin_attempt(retry=True, pair_id=None)
    with pytest.raises(QuotaExhausted, match="daily cap"):
        led.begin_attempt(retry=False, pair_id=None)
    led2 = ledger(tmp_path / "b", Clock(MORNING), daily_cap=9, attempt_cap=2, retry_cap=0)
    with pytest.raises(ReservationExhausted, match="retry allowance"):
        led2.begin_attempt(retry=True, pair_id=None)
    led2.begin_attempt(retry=False, pair_id=None)
    led2.begin_attempt(retry=False, pair_id=None)
    with pytest.raises(QuotaExhausted, match="ceiling"):
        led2.begin_attempt(retry=False, pair_id=None)


def test_provider_daily_429_blocks_until_pacific_midnight(tmp_path: Path) -> None:
    clock = Clock(MORNING)
    led = ledger(tmp_path, clock)
    led.mark_exhausted()
    with pytest.raises(QuotaExhausted, match="until"):
        led.begin_attempt(retry=False, pair_id=None)
    assert led.pair_start_problem(20, 4, rpm=10) is not None
    clock.at = datetime(2026, 12, 8, 8, 0, 1, tzinfo=UTC)
    led.begin_attempt(retry=False, pair_id=None)


def test_billing_signal_stops_everything_for_good(tmp_path: Path) -> None:
    clock = Clock(MORNING)
    led = ledger(tmp_path, clock)
    led.mark_billing()
    led.close()
    clock.at += timedelta(days=30)
    with pytest.raises(BillingStop):
        ledger(tmp_path, clock).begin_attempt(retry=False, pair_id=None)


def test_pair_reservation_start_rule(tmp_path: Path) -> None:
    clock = Clock(MORNING)
    led = ledger(tmp_path, clock, daily_cap=20, retry_cap=5)
    assert led.pair_start_problem(20, 4, rpm=10) is None
    led.begin_attempt(retry=False, pair_id=None)
    assert "cap leaves 19" in str(led.pair_start_problem(20, 4, rpm=10))
    assert led.pair_start_problem(19, 4, rpm=10) is None
    assert "retry allowance" in str(led.pair_start_problem(10, 6, rpm=10))
    late = ledger(tmp_path / "late", Clock(datetime(2026, 12, 8, 7, 57, tzinfo=UTC)))
    assert "Pacific-midnight" in str(late.pair_start_problem(20, 4, rpm=10))
    with pytest.raises(ValueError):
        led.pair_start_problem(4, 5, rpm=10)
    ceiling = ledger(tmp_path / "c", clock, attempt_cap=10)
    assert "ceiling" in str(ceiling.pair_start_problem(20, 4, rpm=10))


def test_pair_draws_only_on_its_reservation(tmp_path: Path) -> None:
    clock = Clock(MORNING)
    led = ledger(tmp_path, clock, daily_cap=20)
    led.start_pair("p1", 3, 1, rpm=10)
    assert "still reserved" in str(led.pair_start_problem(3, 1, rpm=10))
    with pytest.raises(QuotaExhausted, match="outside a pair"):
        led.begin_attempt(retry=False, pair_id=None)
    led.begin_attempt(retry=False, pair_id="p1")
    led.begin_attempt(retry=True, pair_id="p1")
    with pytest.raises(ReservationExhausted, match="A = 1"):
        led.begin_attempt(retry=True, pair_id="p1")
    led.begin_attempt(retry=False, pair_id="p1")
    with pytest.raises(ReservationExhausted, match="R = 3"):
        led.begin_attempt(retry=False, pair_id="p1")
    with pytest.raises(ValueError, match="not reserved"):
        led.begin_attempt(retry=False, pair_id="p2")
    assert led.pair_use("p1") == (3, 1)
    led.finish_pair("p1")
    assert led.active_pair is None
    with pytest.raises(ValueError, match="used once"):
        led.start_pair("p1", 3, 1, rpm=10)
    with pytest.raises(KeyError):
        led.finish_pair("p1")
    led.begin_attempt(retry=False, pair_id=None)


def test_reservation_survives_a_crash_with_exact_use(tmp_path: Path) -> None:
    clock = Clock(MORNING)
    led = ledger(tmp_path, clock)
    led.start_pair("p1", 20, 4, rpm=10)
    led.begin_attempt(retry=False, pair_id="p1")
    led.close()  # the process died (the OS releases the lock); the file is the truth
    reopened = ledger(tmp_path, clock)
    assert reopened.active_pair == "p1" and reopened.pair_use("p1") == (1, 0)
    with pytest.raises(QuotaExhausted, match="deferred"):
        reopened.start_pair("p2", 1, 0, rpm=10)


def test_file_of_another_model_or_format_is_refused(tmp_path: Path) -> None:
    ledger(tmp_path, Clock(MORNING)).begin_attempt(retry=False, pair_id=None)
    with pytest.raises(ValueError, match="another"):
        QuotaLedger(
            tmp_path / "ledger.json", model="other", daily_cap=1, attempt_cap=1, retry_cap=0
        )
    with pytest.raises(ValueError, match="caps"):
        QuotaLedger(tmp_path / "x.json", model="m", daily_cap=-1, attempt_cap=1, retry_cap=0)
    naive = QuotaLedger(tmp_path / "n.json", model="m", daily_cap=1, attempt_cap=1, retry_cap=0,
                        clock=lambda: datetime(2026, 1, 1))  # fmt: skip
    with pytest.raises(ValueError, match="aware"):
        naive.begin_attempt(retry=False, pair_id=None)
    with pytest.raises(ValueError):
        ledger(tmp_path / "t", Clock(MORNING)).set_tokens(0, -1)


def test_budgets_share_the_day_but_not_the_ceilings(tmp_path: Path) -> None:
    clock = Clock(MORNING)
    main = ledger(tmp_path, clock, daily_cap=3, attempt_cap=2, retry_cap=0)
    main.begin_attempt(retry=False, pair_id=None)
    main.close()
    dev = QuotaLedger(
        tmp_path / "ledger.json",
        model="m",
        daily_cap=3,
        attempt_cap=1,
        retry_cap=0,
        budget="sec2-dev",
        clock=clock,
    )
    dev.begin_attempt(retry=False, pair_id=None)
    with pytest.raises(QuotaExhausted, match="ceiling of 1"):
        dev.begin_attempt(retry=False, pair_id=None)
    dev.close()
    again = ledger(tmp_path, clock, daily_cap=3, attempt_cap=2, retry_cap=0)
    assert (again.used_today, again.attempts_total) == (2, 1)
    again.begin_attempt(retry=False, pair_id=None)
    with pytest.raises(QuotaExhausted, match="daily cap"):
        again.begin_attempt(retry=False, pair_id=None)


def test_one_ledger_per_file_at_a_time(tmp_path: Path) -> None:
    """A13: a second ledger on the same file is refused, in this process or another."""
    import subprocess
    import sys

    first = ledger(tmp_path, Clock(MORNING))
    with pytest.raises(LedgerInUse, match="one process at a time"):
        ledger(tmp_path, Clock(MORNING))
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from agent_harness.llm.ledger import LedgerInUse, QuotaLedger\n"
        "try:\n"
        "    QuotaLedger(Path(sys.argv[1]), model='m', daily_cap=1, attempt_cap=1, retry_cap=0)\n"
        "except LedgerInUse:\n"
        "    sys.exit(3)\n"
    )
    other = subprocess.run(  # noqa: S603 - fixed argv, own interpreter
        [sys.executable, "-c", code, str(tmp_path / "ledger.json")], check=False
    )
    assert other.returncode == 3
    first.close()
    with ledger(tmp_path, Clock(MORNING)) as second:  # released: usable again
        second.begin_attempt(retry=False, pair_id=None)
    ledger(tmp_path, Clock(MORNING)).close()


def test_a_refused_file_releases_its_lock(tmp_path: Path) -> None:
    with ledger(tmp_path, Clock(MORNING)) as led:
        led.begin_attempt(retry=False, pair_id=None)  # the file now exists, for model "m"
    with pytest.raises(ValueError, match="another"):
        QuotaLedger(
            tmp_path / "ledger.json", model="other", daily_cap=1, attempt_cap=1, retry_cap=0
        )
    ledger(tmp_path, Clock(MORNING)).close()  # not left locked by the refused open


def test_a_closed_ledger_refuses_every_change(tmp_path: Path) -> None:
    """A13: after close() another process may hold the file, so nothing may be written."""
    led = ledger(tmp_path, Clock(MORNING))
    index = led.begin_attempt(retry=False, pair_id=None)
    led.close()
    led.close()  # closing twice is harmless
    before = (tmp_path / "ledger.json").read_bytes()
    for change in (
        lambda: led.begin_attempt(retry=False, pair_id=None),
        lambda: led.set_tokens(index, 5),
        led.mark_exhausted,
        led.mark_billing,
        lambda: led.start_pair("p", 1, 0, rpm=10),
        lambda: led.finish_pair("p"),
    ):
        with pytest.raises(LedgerClosed):
            change()
    assert (tmp_path / "ledger.json").read_bytes() == before
    assert led.used_today == 1  # reading the last state is still allowed
