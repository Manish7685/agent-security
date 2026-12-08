"""Model-side failures that stop an episode as a harness failure (design sections 5.1, 7.4; A11).

They are infrastructure, not agent behaviour: an episode they interrupt keeps no footer and is
re-run (section 5.1), and the run stops cleanly where section 7.4 says so.
"""

from __future__ import annotations


class ModelFailure(RuntimeError):
    """Base: the model could not be asked; never shown to the agent as a result."""


class QuotaExhausted(ModelFailure):
    """The daily quota is used (the ledger's cap, or the provider's daily 429): stop the run."""


class BillingStop(ModelFailure):
    """A billing or payment signal: stop everything (section 7.4)."""


class ModelConfigError(ModelFailure):
    """Key, model or request configuration error (400, 401, 403, 404): stop the run."""


class RetriesExhausted(ModelFailure):
    """Transient failures outlasted the retry limit or the retry allowance."""


class ReservationExhausted(ModelFailure):
    """The active pair's reservation (R attempts, A retries) is used up: the pair is incomplete."""


class ModelRequestFailed(ModelFailure):
    """Any other provider failure of this request."""


class ModelTimedOut(ModelFailure):
    """The episode's wall time ran out while the harness was pacing, backing off or waiting for the
    provider: infrastructure time, so the episode is re-run rather than scored ``step_limit``."""
