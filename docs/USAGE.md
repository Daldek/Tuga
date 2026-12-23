# Usage

Tuga is a library: a server of a Nogat tool takes it as a dependency. It has no
command line, no server and no settings of its own.

## When to use it

- You develop a server of the ecosystem that a front or another tool calls.
- Not for a script or a tool without a server.

## Parts

| Module | Holds | State |
|---|---|---|
| `tuga` | the layer around an ASGI app: clients' keys, the run key, limits, error documents | here |
| `tuga` | the trusted proxy, `/health`, `nogat-server/1`, the cache of providers' answers | not yet |
| `tuga.client` | the client with which a front or a tool calls a tool's server | not yet |
| `tuga.testing` | the conformance suite a server runs against itself | not yet |

The rules these parts carry out are the standard's:
[AGENT_INTERFACE §6](https://github.com/Daldek/Nogat/blob/main/standards/AGENT_INTERFACE.md).

## Taking the layer

```python
from tuga import Layer, client_keys, credential

app = Layer(
    app,
    clients=client_keys("gamma"),
    run_key=credential("gamma", "api"),
    is_keyed_run=lambda method, path: (method, path) in KEYED_RUNS,
    request_limit=300,
    request_window=60,
    job_limit=2,
)
```

`gamma` is the serving tool. Put the layer inside the access log, so that its refusals
are logged, and outside everything else. `client_keys` and `credential` raise
`TugaError` when the server must not start: print its `message` and exit; it never
holds a key.

| Key | Fixed file under `<config>/nogat/keys/` | Else the file named by |
|---|---|---|
| clients' keys | `gamma-front.key` | `GAMMA_FRONT_KEY_FILE` |
| run key | `gamma-api.key` | `GAMMA_API_KEY_FILE` |

The clients' file has one line per key: the client's name, a space and the key, 64
lower-case hexadecimal digits (`openssl rand -hex 32`). A client stands on two lines
while its new key replaces the old. Mode `0600`, or `0640` for a container's group.

| Request | Answer |
|---|---|
| `GET /health` | passes, never limited |
| key file, no key or an unknown one | `401 unauthorized`, `front_key_missing` or `front_key_invalid` |
| key file, a keyed run | `403 forbidden`, `public_read_only` |
| no key file, a keyed run without the right `X-API-Key` | `401 unauthorized`, `api_key_missing`, `api_key_invalid` or `api_key_not_configured` |
| over the limit | `429 rate_limited`, `request_limit`, with `Retry-After` |

`is_keyed_run` gets the method and the path; a `HEAD` counts as its `GET`. A keyed run
that only the body or the query tells, such as a job's command or a route that also
answers a plan, the server checks itself with `caller(scope).run_refused(scope)`: an
answer to send, or `None` when the run may start.

A server with jobs asks the layer before it starts one:

```python
from tuga import caller

who = caller(scope)
slot = who.start_job()
if slot is None:
    return await who.job_limit_reached(scope)(scope, receive, send)
# … and when the job ended, however it ended:
slot.release()
```

## Schemas

`src/tuga/schemas/nogat/` holds copies of Nogat's error registry and of the schemas of
its error and server documents; they are installed with the package.
