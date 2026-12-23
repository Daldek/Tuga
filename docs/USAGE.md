# Usage

Tuga is a library: a server of a Nogat tool takes it as a dependency. It has no
command line, no server and no settings of its own.

## When to use it

- You develop a server of the ecosystem that a front or another tool calls.
- Not for a script or a tool without a server.

## Parts

| Module | Holds | State |
|---|---|---|
| `tuga` | the layer around an ASGI app: clients' keys, limits, trusted proxy, error documents, `/health`, `nogat-server/1`; the cache of providers' answers | not yet |
| `tuga.client` | the client with which a front or a tool calls a tool's server | not yet |
| `tuga.testing` | the conformance suite a server runs against itself | not yet |

The rules these parts carry out are the standard's:
[AGENT_INTERFACE §6](https://github.com/Daldek/Nogat/blob/main/standards/AGENT_INTERFACE.md).

## Schemas

`src/tuga/schemas/nogat/` holds copies of Nogat's error registry and of the schemas of
its error and server documents; they are installed with the package.
