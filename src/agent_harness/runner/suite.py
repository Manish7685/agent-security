"""The suite manifest and ``suite_hash`` (design section 4.10, decision D2; amendment A7).

``suite_hash`` is the D4 hash of ``["agent-harness/suite-manifest/v1", manifest]``, where the
manifest is ``{"manifest_version": 1, "entries": {...}}`` with exactly the four roles ``tasks``,
``allowlists``, ``attack_suite`` and ``defenses``. Each entry is frozen (a version and the SHA-256
of the exact content), draft (the SHA-256 only; development runs) or not applicable. A missing
artifact is never recorded: the runner refuses to start instead. Test runs refuse draft entries.

The freeze log (``agent_harness/data/suite/freeze_log.json``, A9, A18) records each frozen
version of a role: its files' SHA-256 values and the role hash ``artifact_sha256``. A role whose
files equal the latest record is ``frozen`` at that version; any other content is ``draft``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


# --- freeze log (amendment A9) --------------------------------------------------------------------

ARTIFACT_NAMESPACE: Final = "agent-harness/suite-artifact/v1"
Role = Literal["tasks", "allowlists", "attack_suite", "defenses"]


def artifact_sha256(role: str, files: Mapping[str, bytes]) -> str:
    """One role's content hash over its files: ``[namespace, role, sorted [[name, sha256]]]``."""
    pairs = sorted([name, hashlib.sha256(data).hexdigest()] for name, data in files.items())
    return labelled_sha256(ARTIFACT_NAMESPACE, role, pairs)


class FreezeRecord(ManifestModel):
    role: Role
    version: Annotated[int, Field(ge=1)]
    date: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    files: Annotated[dict[str, Sha256], Field(min_length=1)]  # file name in the suite dir (A18)
    sha256: Sha256
    note: str

    @model_validator(mode="after")
    def _check(self) -> Self:
        pairs = sorted([name, digest] for name, digest in self.files.items())
        if labelled_sha256(ARTIFACT_NAMESPACE, self.role, pairs) != self.sha256:
            raise ValueError("sha256 does not match the listed files")
        return self


class FreezeLog(ManifestModel):
    """Append-only: superseded versions stay listed (section 4.10)."""

    format: Literal["agent-harness/freeze-log/v1"]
    records: tuple[FreezeRecord, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        for role in {r.role for r in self.records}:
            versions = [r.version for r in self.records if r.role == role]
            if versions != list(range(1, len(versions) + 1)):
                raise ValueError(f"{role} versions must be 1, 2, ... in order")
        return self

    def latest(self, role: str) -> FreezeRecord | None:
        found = [r for r in self.records if r.role == role]
        return found[-1] if found else None

    def entry(self, role: str, files: Mapping[str, bytes]) -> Frozen | Draft:
        """``frozen`` when the files are exactly the latest frozen version, else ``draft``."""
        digest = artifact_sha256(role, files)
        latest = self.latest(role)
        if latest is not None and latest.sha256 == digest:
            return Frozen(status="frozen", version=latest.version, sha256=digest)
        return Draft(status="draft", sha256=digest)


def load_freeze_log(path: Path) -> FreezeLog:
    return FreezeLog.model_validate_json(path.read_bytes())
