"""The pure parts of the sandbox comparison; no sandbox is started here."""

from sandbox_comparison.compare import probes, summary, verdict


def test_only_an_explicit_allowed_counts_as_allowed() -> None:
    assert verdict("ALLOWED 3\n") == "ALLOWED"
    assert verdict("BLOCKED OSError\n") == "BLOCKED"
    assert verdict("") == "BLOCKED"


def test_summary_median_and_p95() -> None:
    assert summary([3.0, 1.0, 2.0]) == {"n": 3, "median_s": 2.0, "p95_s": 3.0}


def test_probe_scripts_are_valid_python(tmp_path) -> None:  # type: ignore[no-untyped-def]
    for name, script in probes(tmp_path / "sentinel.txt").items():
        compile(script, name, "exec")
