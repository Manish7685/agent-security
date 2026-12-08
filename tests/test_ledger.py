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
    TokenAdmissionDeferred,
    UnknownTokenUsage,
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


# --- I-19 token admission control -----------------------------------------------------------------


def token_ledger(tmp_path: Path, clock: Clock, ceiling: int = 10_000, **caps: int) -> QuotaLedger:
    values = {"daily_cap": 50, "attempt_cap": 3111, "retry_cap": 334} | caps
    return QuotaLedger(
        tmp_path / "ledger.json",
        model="m",
        clock=clock,
        daily_cap=values["daily_cap"],
        attempt_cap=values["attempt_cap"],
        retry_cap=values["retry_cap"],
        token_ceiling=ceiling,
    )


def test_admission_reserves_before_work_and_defers_what_does_not_fit(tmp_path: Path) -> None:
    led = token_ledger(tmp_path, Clock(MORNING))
    key = led.reserve_tokens("ep-1", requests=3, per_request=2_500)  # 7,500 of 10,000
    assert key == "ep-1#1" and led.tokens_reserved_open == 7_500
    before = (tmp_path / "ledger.json").read_bytes()
    with pytest.raises(TokenAdmissionDeferred, match="token admission") as caught:
        led.reserve_tokens("ep-2", requests=2, per_request=2_500)  # 5,000 more does not fit
    assert isinstance(caught.value, QuotaExhausted)  # the runner stops cleanly on it
    assert (tmp_path / "ledger.json").read_bytes() == before  # a refusal writes nothing
    assert led.reserve_tokens("ep-2", requests=1, per_request=2_500) == "ep-2#1"  # exactly fits


def test_attempts_reconcile_against_provider_totals_and_unknown_counts_at_the_plan(
    tmp_path: Path,
) -> None:
    led = token_ledger(tmp_path, Clock(MORNING))
    key = led.reserve_tokens("ep", requests=3, per_request=2_500)
    first = led.begin_attempt(retry=False, pair_id=None, reservation=key)
    assert led.tokens_counted_today == 2_500  # in flight: counted at the planning figure
    led.set_tokens(first, 1_800)
    assert (led.tokens_counted_today, led.reservation_use(key)) == (1_800, 1_800)
    assert led.tokens_reserved_open == 7_500 - 1_800
    led.begin_attempt(retry=False, pair_id=None, reservation=key)  # total never reported
    assert led.tokens_counted_today == 1_800 + 2_500  # unknown is never assumed to be zero
    data = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert data["attempts"][0] | {"tokens": None} == {
        "at": MORNING.isoformat(),
        "budget": "main",
        "retry": False,
        "pair": None,
        "tokens": None,
        "reservation": key,
        "planned": 2_500,
    }


def test_release_returns_unused_tokens_to_the_day(tmp_path: Path) -> None:
    led = token_ledger(tmp_path, Clock(MORNING))
    key = led.reserve_tokens("ep", requests=4, per_request=2_500)  # the whole 10,000
    led.set_tokens(led.begin_attempt(retry=False, pair_id=None, reservation=key), 1_500)
    with pytest.raises(TokenAdmissionDeferred):
        led.reserve_tokens("next", requests=1, per_request=1_100)
    assert led.release_tokens(key) == 0
    record = led.reservation(key)
    assert (record["status"], record["used"], record["overrun"]) == ("released", 1_500, 0)
    assert led.tokens_reserved_open == 0 and led.tokens_counted_today == 1_500
    led.reserve_tokens("next", requests=7, per_request=1_100)  # 7,700 + 1,500 fits now
    with pytest.raises(ValueError, match="already released"):
        led.release_tokens(key)
    with pytest.raises(ValueError, match="not open"):
        led.begin_attempt(retry=False, pair_id=None, reservation=key)


def test_an_overrun_is_reported_not_cut_off_and_stays_counted(tmp_path: Path) -> None:
    led = token_ledger(tmp_path, Clock(MORNING))
    key = led.reserve_tokens("ep", requests=1, per_request=1_000)
    led.set_tokens(led.begin_attempt(retry=False, pair_id=None, reservation=key), 900)
    second = led.begin_attempt(retry=True, pair_id=None, reservation=key)  # past its reservation
    led.set_tokens(second, 700)
    assert led.release_tokens(key) == 600
    assert led.reservation(key)["overrun"] == 600 and led.tokens_counted_today == 1_600


def test_a_crashed_process_reservation_is_reconciled_when_the_ledger_reopens(
    tmp_path: Path,
) -> None:
    clock = Clock(MORNING)
    led = token_ledger(tmp_path, clock)
    key = led.reserve_tokens("ep", requests=4, per_request=2_500)
    led.set_tokens(led.begin_attempt(retry=False, pair_id=None, reservation=key), 2_000)
    led.begin_attempt(retry=False, pair_id=None, reservation=key)  # in flight at the crash
    led.close()  # the process ends without releasing
    stored = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert stored["token_reservations"][key]["status"] == "open"  # kept across the crash
    again = token_ledger(tmp_path, clock)
    record = again.reservation(key)
    assert (record["status"], record["used"]) == ("reconciled_after_crash", 2_000 + 2_500)
    assert again.tokens_reserved_open == 0 and again.tokens_counted_today == 4_500


def test_a_token_controlled_ledger_needs_a_reservation_for_every_attempt(tmp_path: Path) -> None:
    led = token_ledger(tmp_path, Clock(MORNING))
    with pytest.raises(ValueError, match="needs a token reservation"):
        led.begin_attempt(retry=False, pair_id=None)
    with pytest.raises(ValueError, match="not open"):
        led.begin_attempt(retry=False, pair_id=None, reservation="nope#1")
    plain = ledger(tmp_path / "plain", Clock(MORNING))
    with pytest.raises(ValueError, match="no token ceiling"):
        plain.reserve_tokens("ep", requests=1, per_request=1)
    assert plain.token_admission_problem(10**9) is None


def test_admission_counts_only_the_current_pacific_day(tmp_path: Path) -> None:
    clock = Clock(MORNING)
    led = token_ledger(tmp_path, clock)
    key = led.reserve_tokens("ep", requests=4, per_request=2_500)
    led.set_tokens(led.begin_attempt(retry=False, pair_id=None, reservation=key), 9_000)
    led.release_tokens(key)
    with pytest.raises(TokenAdmissionDeferred):
        led.reserve_tokens("late", requests=1, per_request=2_500)
    clock.at = next_pacific_midnight(MORNING) + timedelta(minutes=1)
    assert led.tokens_counted_today == 0
    led.reserve_tokens("late", requests=4, per_request=2_500)


def test_a_pair_reserves_tokens_with_its_requests_and_releases_them_together(
    tmp_path: Path,
) -> None:
    clock = Clock(MORNING)
    led = token_ledger(tmp_path, clock, ceiling=60_000)
    with pytest.raises(ValueError, match="tokens per request"):
        led.start_pair("p1", 20, 4, rpm=12)
    with pytest.raises(TokenAdmissionDeferred, match="pair p1 deferred"):
        led.start_pair("p1", 20, 4, rpm=12, tokens_per_request=3_100)  # 62,000 > 60,000
    led.start_pair("p1", 20, 4, rpm=12, tokens_per_request=2_500)  # 50,000
    i = led.begin_attempt(retry=False, pair_id="p1")  # tagged with the pair's reservation
    led.set_tokens(i, 2_000)
    key = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))["pairs"]["p1"][
        "token_reservation"
    ]
    assert led.reservation_use(key) == 2_000
    with pytest.raises(ValueError, match="finish_pair"):
        led.release_tokens(key)
    led.close()
    again = token_ledger(tmp_path, clock, ceiling=60_000)  # a crash keeps the pair's reservation
    assert again.reservation(key)["status"] == "open" and again.tokens_reserved_open == 48_000
    assert again.finish_pair("p1") == 0
    assert again.reservation(key)["status"] == "released" and again.tokens_reserved_open == 0


def test_a_ledger_without_token_reservations_keeps_its_file_format(tmp_path: Path) -> None:
    """Ledgers written before I-19 (the SEC-2 development run) load and save unchanged."""
    led = ledger(tmp_path, Clock(MORNING))
    led.set_tokens(led.begin_attempt(retry=False, pair_id=None), 1_657)
    data = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert "token_reservations" not in data
    assert set(data["attempts"][0]) == {"at", "budget", "retry", "pair", "tokens"}
    led.close()
    again = token_ledger(tmp_path, Clock(MORNING))  # reopened with a ceiling: old totals count
    assert again.tokens_counted_today == 1_657


def test_an_unknown_legacy_total_fails_closed_instead_of_counting_as_zero(tmp_path: Path) -> None:
    """An attempt recorded before token admission, with no total and no planning figure, makes
    today's usage uncountable: nothing is admitted that day (I-19)."""
    clock = Clock(MORNING)
    plain = ledger(tmp_path, clock)
    plain.begin_attempt(retry=False, pair_id=None)  # its total was never reported
    plain.close()
    led = token_ledger(tmp_path, clock, ceiling=225_000)
    before = (tmp_path / "ledger.json").read_bytes()
    with pytest.raises(UnknownTokenUsage, match="cannot be counted") as caught:
        led.reserve_tokens("ep", requests=1, per_request=1)
    assert isinstance(caught.value, TokenAdmissionDeferred)  # the runner stops cleanly on it
    with pytest.raises(UnknownTokenUsage):
        led.start_pair("p1", 16, 4, rpm=12, tokens_per_request=2_500)
    with pytest.raises(UnknownTokenUsage):
        _ = led.tokens_counted_today
    assert (tmp_path / "ledger.json").read_bytes() == before  # nothing was written
    clock.at = next_pacific_midnight(MORNING) + timedelta(minutes=1)
    assert led.reserve_tokens("ep", requests=1, per_request=1) == "ep#1"  # the next day counts


def test_a_known_legacy_total_or_a_planned_unknown_does_not_block(tmp_path: Path) -> None:
    clock = Clock(MORNING)
    plain = ledger(tmp_path, clock)
    plain.set_tokens(plain.begin_attempt(retry=False, pair_id=None), 1_657)
    plain.close()
    led = token_ledger(tmp_path, clock, ceiling=225_000)
    key = led.reserve_tokens("ep", requests=8, per_request=2_500)
    led.begin_attempt(retry=False, pair_id=None, reservation=key)  # unknown, but planned
    assert led.tokens_counted_today == 1_657 + 2_500


def test_a_pair_attempt_must_use_its_own_pairs_reservation(tmp_path: Path) -> None:
    led = token_ledger(tmp_path, Clock(MORNING), ceiling=225_000)
    episode = led.reserve_tokens("ep", requests=1, per_request=1_000)
    led.start_pair("p1", 20, 4, rpm=12, tokens_per_request=2_500)
    pair_key = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))["pairs"]["p1"][
        "token_reservation"
    ]
    attempts = len(json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))["attempts"])
    with pytest.raises(ValueError, match="does not belong to pair p1"):
        led.begin_attempt(retry=False, pair_id="p1", reservation=episode)
    with pytest.raises(ValueError, match="does not belong to pair None"):
        led.begin_attempt(retry=False, pair_id=None, reservation=pair_key)
    data = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert len(data["attempts"]) == attempts  # a refused attempt is not recorded
    i = led.begin_attempt(retry=False, pair_id="p1", reservation=pair_key)  # matching: allowed
    assert led._attempts[i]["reservation"] == pair_key


def test_a_pair_without_tokens_accepts_no_token_reservation(tmp_path: Path) -> None:
    led = ledger(tmp_path, Clock(MORNING))
    led.start_pair("p1", 16, 4, rpm=12)
    with pytest.raises(ValueError, match="does not belong to pair p1"):
        led.begin_attempt(retry=False, pair_id="p1", reservation="ep#1")
