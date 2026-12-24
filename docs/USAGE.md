# Usage

Tuga is a library: a server of a Nogat tool takes it as a dependency. It has no
command line, no server and no settings of its own.

## When to use it

- You develop a server of the ecosystem that a front or another tool calls.
- Not for a script or a tool without a server.

## Parts

| Module | Holds | State |
|---|---|---|
| `tuga` | the layer around an ASGI app: clients' keys, the run key, limits, the trusted proxy, `/health`, `nogat-server/1`, error documents | here |
| `tuga` | `ProviderCache`, the cache of providers' answers | here |
| `tuga.client` | the client with which a front or a tool calls a tool's server; needs the extra `client` | here |
| `tuga.testing` | the conformance suite a server runs against itself; needs the extra `testing` | here |

The rules these parts carry out are the standard's:
[AGENT_INTERFACE §6](https://github.com/Daldek/Nogat/blob/main/standards/AGENT_INTERFACE.md).

## Taking the layer

```python
from tuga import Layer, Service, client_keys, credential

app = Layer(
    app,
    service=Service(tool="gamma", version=__version__, capabilities=["series"]),
    clients=client_keys("gamma"),
    run_key=credential("gamma", "api"),
    is_keyed_run=lambda method, path: (method, path) in KEYED_RUNS,
    request_limit=300,
    request_window=60,
    job_limit=2,
    trusted_proxies="127.0.0.1",
    hosts=["https://gamma.example.org/"],
    checks={"database_unavailable": database_answers},
)
```

`gamma` is the serving tool. A server that listens beyond its own computer asks for its
clients' keys with `client_keys("gamma", required=True)`: without a key file it does not
start. Put the layer inside the access log, so that its refusals
are logged, and outside everything else. `client_keys`, `credential` and `Layer` raise
`TugaError` when the server must not start: print its `message` and exit; it never
holds a key. A `_FILE` variable that is set and blank stops the start as well.

| Key | Fixed file under `<config>/nogat/keys/` | Else the file named by |
|---|---|---|
| clients' keys | `gamma-front.key` | `GAMMA_FRONT_KEY_FILE` |
| run key | `gamma-api.key` | `GAMMA_API_KEY_FILE` |

`credential_source("gamma", "front").to_dict()` is the credential's entry of
`config show --json` (Nogat DEV-18.6): its state, its two places, the one it comes from
and whether the fixed file hides another. `ClientKeys.source` holds the same.

The clients' file has one line per key: the client's name, a space and the key, 64
lower-case hexadecimal digits (`openssl rand -hex 32`). A client stands on two lines
while its new key replaces the old. Mode `0600`, or `0640` for a container's group.

| Request | Answer |
|---|---|
| `GET` or `HEAD` `/health` | the server's state, without a key and never limited |
| `GET /api/v1/server` | the server's `nogat-server/1` |
| a path with a control character (`%0A`) | `404 not_found`, before any other check |
| key file, no key or an unknown one | `401 unauthorized`, `front_key_missing` or `front_key_invalid` |
| key file, a keyed run | `403 forbidden`, `public_read_only` |
| no key file, another `Host` | `403 forbidden`, `invalid_host` |
| no key file, a write from a page of another site | `403 forbidden`, `cross_site` |
| a `POST` body of another type | `400 validation_error`, `content_type` |
| no key file, a keyed run without the right `X-API-Key` | `401 unauthorized`, `api_key_missing`, `api_key_invalid` or `api_key_not_configured` |
| over the limit | `429 rate_limited`, `request_limit`, with `Retry-After` |

With a key file each key is one client under `request_limit` and `job_limit`; without
one each IPv4 address and each IPv6 /64 network, which one subscriber holds whole.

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
with slot:  # gives the place back if the job does not start
    job = jobs.start(options)
    job.slot = slot  # and in the job, however it ends: slot.release()
    slot.keep()
```

The job holds the slot: one that nothing refers to any more is given back.

`request_limit` counts every request but `/health`; `is_limited`, given a method and a path,
leaves out those it is false for, such as the files of a page. A server that also limits
some requests apart, such as its plans, keeps a `RateLimiter` for them for its whole life:

```python
from tuga import RateLimiter, caller, problem

plans = RateLimiter(20, 600)  # of one client in any 600 s

wait = plans.wait(caller(scope).client)  # counts this one; 0, or the seconds to wait
if wait:
    refused = problem(
        scope, "rate_limited", "Too many plans",
        reason="plan_limit", headers={"Retry-After": str(wait)},
    )
```

It knows a client by what it is given: `caller(scope).client` is the one the layer counts,
a key, an IPv4 address or an IPv6 /64 network. A client is forgotten when the window of its
last request ends, also on a server that nobody asks anything more; at most 20 000 are in
memory (`most`), and beyond them the one seen last longest ago is forgotten.

An answer of `problem` is English, or Polish for `Accept-Language: pl`: give its
`message` and `hint` as `{"en": …, "pl": …}`.

### Behind a proxy

`trusted_proxies` lists addresses, networks (`172.18.0.0/16`) and `unix`, every peer of
a Unix socket; `127.0.0.1` by default. A host's name or `*` stops the start.
`proxy_prefix=True` says that the proxy sets `X-Forwarded-Prefix`; without it the header
is ignored.

| Header | Taken from | Gives |
|---|---|---|
| `X-Forwarded-For` | a trusted proxy; never with a key file | the client: the right-most address that is no trusted proxy |
| `X-Forwarded-Proto` | a trusted proxy; with a key file, a known key | the scheme, `http` or `https` |
| `X-Forwarded-Prefix` | a trusted proxy with `proxy_prefix=True`; with a key file, a known key | the path the proxy serves the server under |
| `X-Forwarded-Host`, `Forwarded`, `X-Real-IP` | nobody | – |

- A value that is malformed, or a repeated scheme or prefix, counts as absent. Left of a
  malformed entry of `X-Forwarded-For` nothing is believed.
- The app sees the result in the scope's `client` and `scheme`, and of the headers only
  a scheme and a prefix that were taken.
- The proxy sets or clears each of the three headers itself: most pass on what their
  client sent, and that would be believed too. The lines are below.
- Switch the server's own handling off, or the address is read twice: uvicorn's is on by
  default (`proxy_headers=False`, `--no-proxy-headers`).

Apache, for a server at the root of its host:

```apache
ProxyPreserveHost On
RequestHeader unset X-Forwarded-For
RequestHeader set X-Forwarded-Proto "https"
RequestHeader unset X-Forwarded-Prefix
ProxyPass "/" "http://127.0.0.1:8070/"
```

`mod_proxy_http` then adds the client's address as `X-Forwarded-For`. nginx:

```nginx
proxy_set_header Host $http_host;
proxy_set_header X-Forwarded-For $remote_addr;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header X-Forwarded-Prefix "";
```

A proxy that serves the server under `/gamma` sets the prefix to `/gamma` in place of
clearing it, and the server takes `proxy_prefix=True`.

The layer is tried on uvicorn. A server that lets a request set `root_path` (Daphne's
`Daphne-Root-Path`) is not supported, and neither is a `root_path` that only the app
inside the layer knows (`FastAPI(root_path=…)`).

Links and `Location` are relative; only OGC API's links are absolute:

```python
from tuga import absolute_link

absolute_link(scope, "/ogcapi/collections")  # https://<Host><prefix>/ogcapi/collections
```

### Pages of other sites

Any page a person opens can make their browser call a server on their computer or their
network. The layer refuses that, without a setting:

- **Hosts.** The server answers for `localhost`, the loopback addresses and `hosts`: names
  or whole addresses, so pass those of `[nogat] gui` as they are. Ports are not compared.
  A container, a server on a network's address and one behind a proxy that keeps `Host`
  need their name there. Without it a page whose name was pointed at this computer would
  read the server as its own site.
- **Writes.** A method other than `GET`, `HEAD` and `OPTIONS`, and a WebSocket, is refused
  with `Sec-Fetch-Site: cross-site`, and with an `Origin` that is no host of the server
  where the browser says `same-site` or nothing. A program sends neither and passes.
- **Bodies.** A `POST` takes `application/json`; a server that takes files names their
  type too, `content_types=["application/json", "multipart/form-data"]`.

A request with a client's key is not checked for its host and origin: no page has the
key, and a front names its own hosts. The front checks them for its visitors, with this
layer. `/health` answers for any name, since a monitor may call it by an address or a
container's name, and it tells the state and the version only.

### Health and the server's document

`checks` names each dependency the server owns, its database or its store, by the
`reason` of its failure. A check returns whether the dependency works, as a coroutine
function if it waits (another runs in a thread), and limits its own time. Requests share
one run, whose result is kept for a second. One that is false or raises answers `503`
with that `reason`; the log gets the exception, once until the state changes. Never check another tool or a provider.

A front gives `front_health` instead: from the name of the host asked for it returns
`Health()`, or `Health("unreachable", retry_after=60)`, from its last refresh. It then
answers `/api/v1/server` itself, with `server_document` and one `Service` for each
service of the deployment.

## Keeping providers' answers

A command that uses the network never asks its provider once per request of a client, in
any mode of the server: with a key file, without one, on one computer. The tool answers
from one `ProviderCache` and runs its own connector on a miss; Tuga asks no provider.

```python
from tuga import NEVER, ProviderCache

cache = ProviderCache(
    {"agency-current": 3600, "agency-archive": 86_400, "map-tiles": NEVER},
    is_ok=lambda envelope: envelope["status"] == "ok",
)

kept = await cache.get("agency-archive", "series", options, run)
whole = await cache.snapshot("agency-current", "current", {}, run_all, refresh=600)
```

| | `get` | `snapshot` |
|---|---|---|
| for | an answer per command and normalized options | a source's whole answer, which the tool narrows to each request |
| asks the provider | on a miss | on a miss, and in the background once older than `refresh` |
| requests at one time | wait for one run | wait for one run on a miss, else get the last answer |
| after a failure | the next request asks again | nobody asks for `retry` seconds (60); the last answer serves meanwhile |

- The tool declares for each source, from its terms, the seconds an answer may be kept.
  A source it does not declare, or declares `NEVER`, is neither kept nor shared, and an
  answer made from several sources (`("a", "b")`) lasts as the strictest allows.
- `cache.keeps(source)` is 0 for such a source: give its commands `rest.key: true`, since
  each request asks the provider.
- An error and an answer that is not `is_ok` are not kept. At most `size` answers (4096)
  stay, in memory only.
- The result has `value`, `fetched_at`, `age` and `remaining`, for `Age` and
  `Cache-Control`; with `remaining` 0 send `no-store`. Never change `value`: it serves
  other requests too.
- `run` is a coroutine function: a blocking connector runs in `asyncio.to_thread`.
- A kept answer keeps its source's attribution and terms lines, and keeping it gives no
  right to pass the data on.

## Calling a service

Install `tuga[client]`. A caller names the service, not its address:

```python
from tuga.client import SourceUnavailable, connect

async with connect("hydrolog", caller="obserwator") as hydrolog:
    answer = await hydrolog.request("GET", "precip/idf?duration=60")
    answer.status, answer.header("etag"), answer.json()
```

| What | From |
|---|---|
| address | `[nogat.services.hydrolog]` (`tool`, `url`) of `nogat.toml`: the file `NOGAT_CONFIG` names, else `<config>/nogat/nogat.toml` |
| key | the last line naming the caller in `keys/<tool>-front.key`, else in the file `<TOOL>_FRONT_KEY_FILE` names; without a file no key is sent |

`connect` raises `TugaError` for settings or a key file that cannot be used. Keep one
client for a server's life, in its event loop, and close it at the end.

- A path is below `/api/v1/`; one that starts with a slash is below the service's
  address. It is sent as written; one with a `.` or `..` segment raises `ValueError`.
- Any answer of the service is returned as it came, a problem document too. Nothing is
  retried, decompressed or redirected.
- `SourceUnavailable` is raised when the service is missing from the table
  (`service_not_configured`), cannot be reached or breaks off (`connection_failed`) or
  is late (`timeout`). Never compute the answer locally instead. As an answer of your
  own server:

  ```python
  except SourceUnavailable as error:
      reason = error.details["reason"]
      refused = problem(scope, error.code, error.message, reason=reason, details=error.details)
  ```

| Limit | Default | Of |
|---|---|---|
| `connect_timeout` | 5 s | the connection |
| `timeout` | 30 s | `request`: the whole answer; `stream`: its status and headers, once the body is sent |
| `idle_timeout` | 60 s | a streamed body without a byte; an event stream has none |
| `max_connections` | 100 | connections at one time; an open stream holds one |

A front passes bodies on unbuffered with `stream`:

```python
async with service.stream("POST", path, headers=allowed, content=body) as answer:
    async for chunk in answer.chunks():
        ...
```

The service gets the headers you give, the key and what HTTP needs, nothing more; an
`Authorization` you pass is replaced or dropped. Headers of the connection are left out
of the answer.

### Recorded answers in a caller's tests

`connect(…, record=Path("tests/fixtures/hydrolog.json"))` writes every whole answer into
the file: the request's method, path and body, never its headers or the key.
`replay("hydrolog", path)` gives the same client without settings, a key or a network;
a request the file lacks raises `LookupError`. Record again when the service's version
moves, and read the file before committing it.

## Checking a server

A server that takes the layer runs the suite in its tests, with `tuga[testing]` in its
development group:

```python
from tuga.testing import Server, assert_conforms

def test_the_server_keeps_agi_6(tmp_path):
    assert_conforms(
        Server(
            app=create_app(keys=clients_file, store=tmp_path),
            keys=(OLD, NEW),            # two keys of one client in that file
            local=create_app(keys=None, store=tmp_path),
            failing=create_app(keys=None, store=tmp_path / "gone"),
            run_key=RUN_KEY,
            job={"command": "series long", "options": {}},
            keyed_job={"command": "store sync", "options": {}},
            ogcapi="/ogcapi/collections",
        )
    )
```

- The suite finds the keyed routes in the server's OpenAPI document; `keyed_runs` names
  more. It calls the apps in the test's process. On a server that breaks a rule it can
  start a keyed run, so give the apps a store of the test.
- Each rule is a named case (`tuga.testing.CASES`). A failure raises `AssertionError`
  with a line per case; `run` returns the same as a `Report`.
- What the server lacks (no `job`, no `ogcapi`, no `local`) is reported as skipped. A
  rule that does not hold for it yet is left out by name:
  `skip={"page_routes": "until 4.0"}`; the report repeats the reason.
- `request_limit` is the one the apps are made with: a higher one fails, and a lower one
  too, on the app with a key file as far as the suite can count its own requests.
- `logs` names a directory of the server's own log files, searched for the keys beside
  the records of `logging`.

The suite of this version checks standard 1.12.

## Schemas

`src/tuga/schemas/nogat/` holds copies of Nogat's error registry and of the schemas of
its error and server documents; they are installed with the package.
