"""Tuga, the server layer of the Nogat tools.

A server of the ecosystem wraps its ASGI app in `Layer` and gets what AGI §6 of
Nogat's standard asks of every server: the keys of its clients, the limits per client,
the run key, the trusted proxy, `/health`, `nogat-server/1` and error answers.
`ProviderCache` keeps the answers of providers. Both import the standard library only.
"""

from __future__ import annotations

from tuga._cache import NEVER, Provided, ProviderCache
from tuga._errors import TugaError
from tuga._keys import (
    Client,
    ClientKeys,
    CredentialSource,
    client_keys,
    config_dir,
    credential,
    credential_source,
)
from tuga._layer import Caller, Layer, absolute_link, caller
from tuga._limits import JobSlot, RateLimiter
from tuga._problems import Problem, problem
from tuga._server import Health, Service, server_document

__all__ = [
    "NEVER",
    "Caller",
    "Client",
    "ClientKeys",
    "CredentialSource",
    "Health",
    "JobSlot",
    "Layer",
    "Problem",
    "Provided",
    "ProviderCache",
    "RateLimiter",
    "Service",
    "TugaError",
    "__version__",
    "absolute_link",
    "caller",
    "client_keys",
    "config_dir",
    "credential",
    "credential_source",
    "problem",
    "server_document",
]

__version__ = "0.1.0.dev0"
