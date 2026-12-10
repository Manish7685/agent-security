"""Deterministic scorer (SEC-3 step 3; design sections 5.1, 5.5; amendment A19)."""

from agent_harness.scorer.score import SCORER_VERSION, EpisodeScore, ScoreError, score_episode

__all__ = ["SCORER_VERSION", "EpisodeScore", "ScoreError", "score_episode"]
