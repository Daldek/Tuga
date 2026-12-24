# Tuga: instructions for agents developing the project

Tuga is the server layer of the Nogat tools: clients' keys, limits, the trusted proxy,
error documents, `/health`, the client between tools and the conformance suite of the
servers. Profile `tool` (DEV-1.1), as a library: it has no command catalog, CLI, MCP or
REST of its own, so no requirement about them applies to it (DEV §1). User
documentation: [README.md](README.md). Nogat standard 1.12 (in preparation):
[DEVELOPMENT_STANDARDS](https://github.com/Daldek/Nogat/blob/main/standards/DEVELOPMENT_STANDARDS.md),
[AGENT_INTERFACE](https://github.com/Daldek/Nogat/blob/main/standards/AGENT_INTERFACE.md)
§6, whose rules this library carries out.

## Critical rules

- Work on a topic branch `<type>/<topic>` from `develop`; Conventional Commits in English
  (DEV-4.1); no AI attribution (DEV-4.3); git identity set per repository (DEV-4.2).
- Without the author's approval in the session never merge, tag, publish or rewrite
  shared history (DEV-3.3).
- Run `scripts/gate.sh` before every commit and do not commit while it fails (DEV-7.6).
- The rules are Nogat's: a rule that is missing or unclear is changed there first, never
  decided here.
- Every server of the ecosystem runs this code in front of its app. A key never reaches a
  log, an error or an exception's text; keys are compared in constant time.
- `tuga` imports nothing outside the standard library, `tuga.client` httpx only,
  `tuga.testing` httpx and jsonschema
  ([ADR-0001](docs/decisions/0001-one-library-for-the-servers-shared-layer.md)).
- Never edit Nogat's copies, `src/tuga/schemas/nogat/*` and `scripts/nogat_interface.py`
  (DEV-15.6): a Nogat checkout's `uv run scripts/ecosystem.py sync Tuga` writes them and
  their list, `src/tuga/schemas/nogat/README.md`.
- `interface/` is generated: `uv run scripts/generate_interface.py`; the gate fails while
  it is stale (`tests/contract/test_interface.py`).
- Code, docstrings, commits and docs are English (DEV-2.1).

## Environment and commands

```bash
uv sync --locked --all-extras        # environment in .venv (DEV-6.2, DEV-6.3)
scripts/gate.sh                      # ruff format, ruff check, mypy, pytest + coverage, commits
uv run scripts/generate_interface.py # regenerate interface/ (--check compares)
```

Python 3.12 or newer. Tests are offline. Coverage floor 80%.

## Code map

```
src/tuga/__init__.py        # the public API of the layer
src/tuga/_layer.py          # Layer: key check, keyed runs, limits; Caller; absolute_link
src/tuga/_proxy.py          # trusted proxies, the X-Forwarded-* headers
src/tuga/_guard.py          # hosts, cross-site writes, types of a body
src/tuga/_server.py         # /health, nogat-server/1
src/tuga/_keys.py           # key files, their order and what stops the start
src/tuga/_limits.py         # requests in a window, active jobs
src/tuga/_problems.py       # problem documents, in English and Polish
src/tuga/_asgi.py           # reading a request, sending an answer
src/tuga/_cache.py          # ProviderCache: providers' answers, per key and as snapshots
src/tuga/_errors.py         # TugaError, the error registry
src/tuga/client.py          # the client of a service: connect, replay (extra `client`)
src/tuga/testing.py         # the conformance suite: Server, named cases (extra `testing`)
src/tuga/_services.py       # the address table [nogat.services], SourceUnavailable
src/tuga/_recorded.py       # recorded answers, httpx transports
src/tuga/schemas/nogat/     # copies of Nogat's schemas and error registry
scripts/                    # gate, commit check, interface snapshot
interface/                  # the snapshot of the public interface, generated
tests/{unit,integration,contract}
```

## Documentation map

| For | Read |
|---|---|
| What it is, how a server uses it | [README.md](README.md), [docs/USAGE.md](docs/USAGE.md) |
| Why it is the way it is | [docs/DECISIONS.md](docs/DECISIONS.md) |
| Changes | [CHANGELOG.md](CHANGELOG.md) |

## Session workflow

Start (DEV-17.1): read this file and the progress note, run `git status` and
`git log --oneline -10`, confirm the branch. The progress note and the plans are kept
outside the repository (ECO-116); the host's local agent configuration says where.
End: update the progress note (DEV-17.3) and the CHANGELOG (DOC-7.2) before the last
commit. Change only this repository (DEV-17.5).

## Deviations

- DEV-16.2: `docs/CLA.md` is not published yet, as in the other repositories.
