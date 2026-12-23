# Tuga: the server layer of the Nogat tools

## What it is

Tuga is a small Python library for developers of servers in the Nogat ecosystem. A
server wraps its ASGI app in Tuga's layer and gets what every server of the
ecosystem shares: clients' keys, limits per client, the trusted proxy, error
documents and `/health`. Tuga itself has no command line and no server. It is at
its beginning: the package installs, the layer is being written.

## Installation

Prerequisites: Git and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
uv venv .venv
uv pip install "tuga @ git+https://github.com/Daldek/Tuga.git@develop"
.venv/bin/python -c "import tuga; print(tuga.__version__)"
```

## First use

1. Install the package as above.
2. Read in the [usage guide](https://github.com/Daldek/Tuga/blob/main/docs/USAGE.md) what the layer will give a server.
3. Follow the [changelog](https://github.com/Daldek/Tuga/blob/main/CHANGELOG.md) for the first release.

## More

- [Usage guide](https://github.com/Daldek/Tuga/blob/main/docs/USAGE.md)
- [Changelog](https://github.com/Daldek/Tuga/blob/main/CHANGELOG.md)
- [Licence](https://github.com/Daldek/Tuga/blob/main/LICENSE)

MIT licence · Author: Piotr de Bever ([Daldek](https://github.com/Daldek))
