"""Tuga, the server layer of the Nogat tools.

A server of the ecosystem wraps its ASGI app in this layer and gets what AGI §6 of
Nogat's standard asks of every server. The layer imports the standard library only.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0.dev0"
