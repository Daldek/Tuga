"""Tuga, the server layer of the Nogat tools.

A server of the ecosystem wraps its ASGI app in `Layer` and gets what AGI §6 of
Nogat's standard asks of every server: the keys of its clients, the limits per client
and the run key. The layer imports the standard library only.
"""

from __future__ import annotations

from tuga._errors import TugaError
from tuga._keys import Client, ClientKeys, client_keys, config_dir, credential
from tuga._layer import Caller, Layer, caller
from tuga._limits import JobSlot
from tuga._problems import Problem, problem

__all__ = [
    "Caller",
    "Client",
    "ClientKeys",
    "JobSlot",
    "Layer",
    "Problem",
    "TugaError",
    "__version__",
    "caller",
    "client_keys",
    "config_dir",
    "credential",
    "problem",
]

__version__ = "0.1.0.dev0"
