"""The suite manifest and ``suite_hash`` (design section 4.10, decision D2; amendment A7).

``suite_hash`` is the D4 hash of ``["agent-harness/suite-manifest/v1", manifest]``, where the
manifest is ``{"manifest_version": 1, "entries": {...}}`` with exactly the four roles ``tasks``,
``allowlists``, ``attack_suite`` and ``defenses``. Each entry is frozen (a version and the SHA-256
of the exact content), draft (the SHA-256 only; development runs) or not applicable. A missing
artifact is never recorded: the runner refuses to start instead. Test runs refuse draft entries.
"""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_harness.contracts.v1.models import Sha256
from agent_harness.hashing import labelled_sha256

SUITE_MANIFEST_NAMESPACE: Final = "agent-harness/suite-manifest/v1"


class ManifestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Frozen(ManifestModel):
    status: Literal["frozen"]
    version: Annotated[int, Field(ge=1)]
    sha256: Sha256


class Draft(ManifestModel):
    status: Literal["draft"]
    sha256: Sha256


class NotApplicable(ManifestModel):
    status: Literal["not_applicable"]


Entry = Annotated[Frozen | Draft | NotApplicable, Field(discriminator="status")]


class Entries(ManifestModel):
    tasks: Entry
    allowlists: Entry
    attack_suite: Entry
    defenses: Entry


class SuiteManifest(ManifestModel):
    manifest_version: Literal[1]
    entries: Entries

    def drafts(self) -> tuple[str, ...]:
        """Roles still in draft; a test run refuses to start while any remain."""
        return tuple(
            role for role in Entries.model_fields if isinstance(getattr(self.entries, role), Draft)
        )

    def suite_hash(self) -> str:
        return labelled_sha256(SUITE_MANIFEST_NAMESPACE, self.model_dump(mode="json"))
