# Changelog

All notable changes to Tuga. The format follows
[Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `Layer`, ASGI middleware around a server's app (Nogat AGI-6.8 to AGI-6.10, AGI-6.13):
  with a key file every request but `/health` carries a client's key, a run that needs
  the server's own key is refused there (`public_read_only`), and without a key file it
  needs that key in `X-API-Key`; `request_limit` requests in `request_window` seconds
  and `job_limit` active jobs per client. `caller` tells the app who called and
  whether it may start a keyed run that only the request's body or query names.
- `client_keys` and `credential` read key files in the order of Nogat DEV-13.1: the
  fixed file, then the one `<TOOL>_<NAME>_KEY_FILE` names; a key in the environment, a
  file open to others or one that cannot be used stops the start.
- `problem`, an error answer as `application/problem+json` in English or Polish.
- The package `tuga`, the server layer of the Nogat tools: its
  repository with the gate, CI, the copies of Nogat's standard it reads and its
  interface snapshot (`interface/`, Nogat AGI-4.5).
