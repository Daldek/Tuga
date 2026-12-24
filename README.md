# Tuga: the server layer of the Nogat tools

## What it is

Tuga is a small Python library for developers of servers in the Nogat ecosystem. A
server wraps its ASGI app in Tuga's layer and gets what every server of the
ecosystem shares: clients' keys, limits per client, the trusted proxy, error
documents and `/health`. Its cache keeps the answers of data providers as
long as their terms allow, and its client calls another tool's server with the caller's
own key. Its conformance suite checks a server against the rules in the server's own
tests. Tuga itself has no command line and no server.

## Installation

Prerequisites: Git and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
uv venv .venv
uv pip install "tuga @ git+https://github.com/Daldek/Tuga.git@v0.1.0"
# with the client: "tuga[client] @ git+…"
.venv/bin/python -c "import tuga; print(tuga.__version__)"
```

## First use

1. Install the package as above.
2. Read in the [usage guide](https://github.com/Daldek/Tuga/blob/main/docs/USAGE.md) how a server takes the layer.
3. Read in the [changelog](https://github.com/Daldek/Tuga/blob/main/CHANGELOG.md) what each release changes.

## More

- [Usage guide](https://github.com/Daldek/Tuga/blob/main/docs/USAGE.md)
- [Changelog](https://github.com/Daldek/Tuga/blob/main/CHANGELOG.md)
- [Licence](https://github.com/Daldek/Tuga/blob/main/LICENSE)

MIT licence · Author: Piotr de Bever ([Daldek](https://github.com/Daldek))
