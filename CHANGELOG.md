# Changelog

All notable changes to Tuga. The format follows
[Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.1] - 2026-12-26

No server and no client answers otherwise than with 0.1.0.

### Changed

- The copies of Nogat's files are those of standard 1.14; the error registry has the same codes.
- A test pins that a document reaches the caller as the service wrote it, under the former and
  the present names of its fields (Nogat DAT-1.1).

### Fixed

- The test of the memory of idle clients runs on its own clock; it failed on a slow machine.

## [0.1.0] - 2026-12-24

### Added

- `Layer`, ASGI middleware around a server's app (Nogat AGI-6.8 to AGI-6.10, AGI-6.13):
  with a key file every request but `/health` carries a client's key, a run that needs
  the server's own key is refused there (`public_read_only`), and without a key file it
  needs that key in `X-API-Key`; `request_limit` requests in `request_window` seconds
  and `job_limit` active jobs per client: a key, or without a key file an IPv4 address
  or an IPv6 /64 network. `caller` tells the app who called and
  whether it may start a keyed run that only the request's body or query names.
- `client_keys` and `credential` read key files in the order of Nogat DEV-13.1: the
  fixed file, then the one `<TOOL>_<NAME>_KEY_FILE` names; a key in the environment, a
  file open to others or one that cannot be used, and a blank `_FILE` variable stop the
  start, as does a missing file with `client_keys(required=True)`. `credential_source`
  tells where a credential comes from (Nogat DEV-18.6).
- `RateLimiter`, the layer's count of requests in a window, for a server with a limit of
  its own for some of its requests. A client, which may be an address, leaves the memory
  when the window of its last request ends, also while no other request comes.
- `Layer(is_limited=…)`: which requests count under `request_limit`, for a server with a
  page of many files.
- `Layer(trusted_proxies=…)`: the client's address, the scheme and the prefix from
  `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Prefix` of a trusted proxy;
  with a key file the last two from an authenticated request, and no address (Nogat
  AGI-6.9). Without one the prefix counts only with `proxy_prefix=True`. The app gets no other header of a proxy. `absolute_link` builds the links of
  OGC API; `X-Forwarded-Host` is never read.
- `Layer(hosts=…, content_types=…)`: without a client's key a server answers for this
  computer's names and the hosts it is given only (`invalid_host`) and refuses a write of
  another site's page (`cross_site`); a `POST` body is `application/json` unless the
  server names other types.
- `Layer(service=…, checks=…)` answers `/health` (Nogat AGI-6.11) and `/api/v1/server`,
  `nogat-server/1` (Nogat AGI-6.7). A front gives `front_health` and answers the
  latter itself with `server_document`.
- `ProviderCache`, a tool's cache of its providers' answers in every server mode (Nogat
  AGI-6.8): `get` per command and options, `snapshot` for a source's whole answer
  refreshed in the background, one run for requests at one time, nothing kept of a
  source the tool does not declare or forbids.
- `tuga.client` (extra `client`): `connect` finds a service in `[nogat.services]` of
  `nogat.toml` (Nogat DEV-18.1), reads the caller's key to it (Nogat AGI-6.13) and
  returns a client with time limits, streaming both ways and `source_unavailable` for a
  service that does not answer; `replay` answers a caller's tests from a recorded file.
- `tuga.testing` (extra `testing`): the conformance suite of Nogat AGI §6, which a server
  runs against itself in its tests: named cases for its paths, `/health`, problems, keys,
  keyed runs and jobs, limits, the headers of a proxy and its logs.
- `problem`, an error answer as `application/problem+json` in English or Polish.
- The package `tuga`, the server layer of the Nogat tools: its
  repository with the gate, CI, the copies of Nogat's standard it reads and its
  interface snapshot (`interface/`, Nogat AGI-4.5).
