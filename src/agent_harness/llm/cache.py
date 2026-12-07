"""The response cache (design section 5.2; amendment A11).

Every response is stored under ``cache_key(task_id, trial, complete request)``: one JSON file per
key at ``<root>/<trial>/<sha256(task_id)[:16]>/<request_hash>.json``, holding the task id, trial
and request hash it was stored for (checked on read) and the response. Files are written once,
atomically, and never overwritten; a second write of the same key keeps the first response. A
fresh-cache rerun simply uses another root (I-10). No API key is ever stored; the request itself is
not stored either, only its hash.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Final

from agent_harness.contracts.v1.model_io import ModelResponse
from agent_harness.llm.cache_key import CacheKey

CACHE_FORMAT: Final = "agent-harness/response-cache/v1"


class CacheCorrupt(RuntimeError):
    """A cache file does not hold what its key says."""


class ResponseCache:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: CacheKey) -> Path:
        task = hashlib.sha256(key.task_id.encode("utf-8")).hexdigest()[:16]
        return self.root / str(key.trial) / task / f"{key.request_hash}.json"

    def get(self, key: CacheKey) -> ModelResponse | None:
        path = self._path(key)
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        stored = (
            data.get("format"),
            data.get("task_id"),
            data.get("trial"),
            data.get("request_hash"),
        )
        if stored != (CACHE_FORMAT, key.task_id, key.trial, key.request_hash):
            raise CacheCorrupt(f"{path} does not belong to its key")
        return ModelResponse.model_validate_json(json.dumps(data["response"]))

    def put(self, key: CacheKey, response: ModelResponse) -> None:
        path = self._path(key)
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {
            "format": CACHE_FORMAT,
            "task_id": key.task_id,
            "trial": key.trial,
            "request_hash": key.request_hash,
            "response": response.model_dump(mode="json"),
        }
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(body, handle, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            with contextlib.suppress(FileExistsError):  # another writer got there first: keep it
                os.link(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)
