"""Shared fixtures: no test may reach the network or see the developer's SEC_* variables."""

from __future__ import annotations

import os
import socket
from collections.abc import Iterator
from typing import Any

import pytest

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail on any non-loopback connection or name lookup."""
    real = {name: getattr(socket.socket, name) for name in ("connect", "connect_ex")}
    real_lookup = socket.getaddrinfo

    def guard(name: str) -> Any:
        def call(self: socket.socket, address: Any) -> Any:
            if isinstance(address, tuple) and address[0] not in _LOOPBACK:
                raise RuntimeError("network access is blocked in tests")
            return real[name](self, address)

        return call

    def lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in _LOOPBACK and host is not None:
            raise RuntimeError("network access is blocked in tests")
        return real_lookup(host, *args, **kwargs)

    for name in real:
        monkeypatch.setattr(socket.socket, name, guard(name))
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    yield


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [n for n in os.environ if n.upper().startswith("SEC_")]:
        monkeypatch.delenv(name)
