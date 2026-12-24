# ADR-0001: One library for the servers' shared layer

- Date: 2026-12-23
- Status: accepted

## Context

The servers of the Nogat ecosystem repeat one HTTP layer: a key per client, limits,
the trusted proxy, error documents and `/health`. They run on two frameworks,
Starlette and FastAPI. Nogat's standard (AGI §6, ECO-120) defines the rules and has
one library carry them out.

## Options

1. A reference module of Nogat copied into each server: each server would still build
   the limits, the proxy and the client around it.
2. A part of Szkarpawa: the data tools would depend on the framework of the
   computation tools.
3. A small library of its own.

## Decision

Option 3. Tuga is a library without a command line or a server.

- The layer and the providers' cache are in `tuga` and import nothing outside the
  standard library: they wrap any ASGI app.
- The client is in `tuga.client` with an extra for its HTTP library, so that a server
  that only takes the layer installs nothing more.
- The conformance suite is in `tuga.testing` and builds on the client.
- Tuga owns no route of a tool, no catalog, no provider and no setting: the server
  passes it its settings. The rules stay the standard's.

These three modules are the public interface, recorded in `interface/library.json`
(Nogat AGI-4.5); every other module is private.

## Consequences

- A change of the standard's HTTP rules is one change here and a new pin in each server.
- A defect here reaches every server, so each runs the conformance suite in its tests.
