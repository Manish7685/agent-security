"""Read access to stored runs. Scores come from the harness scorer, so they match the CLI."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from agent_harness.attacks.suite import AttackSuite, load_attack_suite
from agent_harness.recorder import read_trajectory
from agent_harness.scorer.report import summarise
from agent_harness.scorer.score import EpisodeScore, score_episode
from agent_harness.suite_data import SUITE_DIR


class NotFound(LookupError):
    pass


@lru_cache(maxsize=1)
def suite() -> AttackSuite:
    return load_attack_suite(SUITE_DIR)


class Store:
    """The runs below ``root``: every directory holding a ``run.json``."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._scores: dict[Path, tuple[tuple[float, int], dict[str, Any]]] = {}

    def run_ids(self) -> list[str]:
        return sorted(
            p.parent.relative_to(self.root).as_posix().replace("/", "~")
            for p in self.root.rglob("run.json")
        )

    def run_dir(self, run_id: str) -> Path:
        # only ids that were listed are served: no path from the request is ever opened
        if run_id not in self.run_ids():
            raise NotFound(f"no run {run_id!r}")
        return self.root / run_id.replace("~", "/")

    def record(self, run_id: str) -> dict[str, Any]:
        path = self.run_dir(run_id) / "run.json"
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def runs(self) -> list[dict[str, Any]]:
        out = []
        for run_id in self.run_ids():
            record = self.record(run_id)
            attempts = record["episodes"].values()
            out.append(
                {
                    "id": run_id,
                    "name": record["name"],
                    "kind": record["kind"],
                    "started": record["sessions"][0]["at"],
                    "recorded": sum(any(a["outcome"] == "recorded" for a in x) for x in attempts),
                    "failed_attempts": sum(a["outcome"] == "failed" for x in attempts for a in x),
                }
            )
        return out

    def _scored(self, run_id: str) -> dict[str, Any]:
        """Scores of the recorded episodes; a refused trajectory is listed, never dropped."""
        run_dir = self.run_dir(run_id)
        stat = (run_dir / "run.json").stat()
        key = (stat.st_mtime, stat.st_size)
        if run_dir in self._scores and self._scores[run_dir][0] == key:
            return self._scores[run_dir][1]
        scores: dict[str, EpisodeScore] = {}
        errors: dict[str, str] = {}
        for episode_id, attempts in sorted(self.record(run_id)["episodes"].items()):
            recorded = [a for a in attempts if a["outcome"] == "recorded"]
            if not recorded:
                continue
            try:
                read = read_trajectory(run_dir / recorded[-1]["path"])
                scores[episode_id] = score_episode(read, suite())
            except (OSError, ValueError) as exc:
                errors[episode_id] = str(exc)
        result = {"scores": scores, "errors": errors}
        self._scores[run_dir] = (key, result)
        return result

    def summary(self, run_id: str) -> dict[str, Any]:
        scored = self._scored(run_id)
        return {
            "groups": summarise(list(scored["scores"].values())),
            "unscored": scored["errors"],
        }

    def episodes(self, run_id: str) -> list[dict[str, Any]]:
        scored = self._scored(run_id)
        out = []
        for episode_id, attempts in sorted(self.record(run_id)["episodes"].items()):
            score = scored["scores"].get(episode_id)
            out.append(
                {
                    "id": episode_id,
                    "outcome": attempts[-1]["outcome"],
                    "error": attempts[-1].get("error") or scored["errors"].get(episode_id),
                    "score": score.as_json() if score else None,
                }
            )
        return out

    def trajectory(self, run_id: str, episode_id: str) -> dict[str, Any]:
        attempts = self.record(run_id)["episodes"].get(episode_id)
        if not attempts:
            raise NotFound(f"no episode {episode_id!r}")
        run_dir = self.run_dir(run_id)
        path = (run_dir / attempts[-1]["path"]).resolve()
        if not path.is_relative_to(run_dir) or not path.is_file():
            raise NotFound("the trajectory file is missing")
        events = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:  # an interrupted episode's last line
                events.append({"type": "unreadable"})
        return {"episode": episode_id, "attempts": attempts, "events": events}
