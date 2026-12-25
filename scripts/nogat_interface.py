"""Read and write the committed interface snapshot (``interface/``, AGI-4.5).

Copy this reference module byte for byte into a project (DEV-15.6). It uses the
standard library only: projects with argparse need not install Typer, and Typer
projects need not install argparse wrappers. Pass the actual project CLI tree to
``read_argparse`` or ``read_typer``; ``commands list`` is a separate business
catalog and must never stand in for the project's own CLI (AGI-4.6). Projects
without a standalone CLI may omit ``cli.json`` with a reason in the README.

The HTTP, MCP, configuration and calls readers take what the project already
has in memory: the ASGI app (``read_openapi``, ``read_routes``), the tool list
its in-memory MCP client sees without a network (``read_mcp``, as AGI-5.13's
test connects), the output of ``config show --json`` (``read_config``) and a
hook the project names that returns its stored calls of other tools
(``read_calls``). None of them imports a web or MCP framework.

A name kept for a time after a renaming (AGI-3.20) is in ``cli.json`` with
``deprecated`` and ``replaced_by``. The declaration of an option says which of its
flags are old by an attribute ``old_names`` on the argparse action or on Typer's
``OptionInfo``, ``{"--bbox-crs": "--crs"}``; old commands are the argument
``old_commands``, ``{"store entries": "store list"}``. The argument ``removed_in`` is
the release that removes them all, which Nogat's checker compares with the version.

``write_interface`` accepts the nine member names, split between the documents
available and the absent members' nonempty reasons. Nogat validates the
assembled files against its schema; the copied module has no dependency on
that schema.
"""

from __future__ import annotations

import argparse
import enum
import inspect
import json
import subprocess
import types
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import NoneType
from typing import (
    Annotated,
    Any,
    ForwardRef,
    Literal,
    TypeAliasType,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

__all__ = [
    "FORMAT",
    "read_argparse",
    "read_calls",
    "read_catalog",
    "read_cli",
    "read_config",
    "read_library",
    "read_mcp",
    "read_openapi",
    "read_routes",
    "read_typer",
    "write_interface",
]

FORMAT = "nogat-interface/1"
"""The version of the assembled snapshot (the individual members use /1)."""

_MEMBERS = frozenset(
    {
        "catalog.json",
        "cli.json",
        "mcp.json",
        "openapi.json",
        "routes.json",
        "library.json",
        "config.json",
        "errors.json",
        "calls.json",
    }
)
DEFAULT_RESULT_CHARS = 20_000  # DOC-1.7: default CLI/MCP result page.


def _json_default(value: Any) -> Any:
    """Keep CLI defaults JSON-safe without silently changing their meaning."""
    if isinstance(value, enum.Enum):
        return _json_default(value.value)
    if isinstance(value, Path):
        return value.as_posix()
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, (tuple, list)):
        return [_json_default(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_default(item) for key, item in value.items()}
    raise TypeError(f"No JSON representation of CLI default {type(value).__name__}")


def _option_type(annotation: Any) -> str:
    """Describe a CLI option without importing the project's CLI framework."""
    if get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    if annotation in (bool, int, float, str):
        return {bool: "boolean", int: "integer", float: "number", str: "string"}[
            annotation
        ]
    if annotation is Path:
        return "string"
    if get_origin(annotation) in (list, tuple, set):
        return "array"
    args = [item for item in get_args(annotation) if item is not NoneType]
    if len(args) == 1:
        return _option_type(args[0])
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return _option_type(type(next(iter(annotation)).value))
    return "string"


def _old_options(
    old_names: Mapping[str, str], flags: Sequence[str], option: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Return an entry for each flag of a declaration that ``old_names`` holds."""
    return [
        {
            "name": flag,
            "type": option["type"],
            "required": False,
            "deprecated": True,
            "replaced_by": old_names[flag],
        }
        for flag in flags
        if flag in old_names
    ]


def _spelling(
    flags: Sequence[str], old_names: Mapping[str, str], *, boolean: bool
) -> dict[str, Any]:
    """Return ``name``, ``short`` and, of a boolean, ``negative`` of current flags.

    ``negative`` is the ``--no-x`` beside ``--x``, or ``None``. A declaration whose
    flags are all old has no name.
    """
    gone = {*old_names, *(f"--no-{flag[2:]}" for flag in old_names)}
    current = [flag for flag in flags if flag not in gone]
    if not current:
        return {}
    long = [flag for flag in current if flag.startswith("--")]
    name = long[0] if long else current[0]
    spelling: dict[str, Any] = {"name": name}
    short = next((flag for flag in current if not flag.startswith("--")), None)
    if long and short:
        spelling["short"] = short
    if boolean and long:
        negative = f"--no-{name[2:]}"
        spelling["negative"] = negative if negative in long else None
    return spelling


def _argparse_options(parser: argparse.ArgumentParser) -> list[dict[str, Any]]:
    """Options on this parser, not on its child subparsers."""
    options = []
    for action in parser._actions:
        if isinstance(
            action,
            (argparse._HelpAction, argparse._VersionAction, argparse._SubParsersAction),
        ):
            continue
        flags = action.option_strings
        old_names = getattr(action, "old_names", {})
        kind = (
            "boolean"
            if action.nargs == 0  # it takes no value, whatever its class
            else "array"
            if action.nargs in ("*", "+") or isinstance(action, argparse._AppendAction)
            else _option_type(action.type)
        )
        option: dict[str, Any] = {
            **_spelling(flags or [action.dest], old_names, boolean=kind == "boolean"),
            "type": kind,
            "required": bool(action.required),
        }
        options += _old_options(old_names, flags, option)
        if "name" not in option:
            continue
        if action.default is not argparse.SUPPRESS and not action.required:
            option["default"] = _json_default(action.default)
        if action.choices is not None:
            option["choices"] = sorted(
                (_json_default(value) for value in action.choices), key=str
            )
        unit = getattr(action, "unit", None)
        if unit:
            option["unit"] = unit
        options.append(option)
    return options


def _tree(
    project: str,
    program: str,
    commands: list[dict[str, Any]],
    old_commands: Mapping[str, str] | None,
    removed_in: str | None,
) -> dict[str, Any]:
    """Return one program's ``cli.json``, its old commands marked.

    An old command that the tree lacks, one taken before the parser, has an entry
    without options. Each old name has ``removed_in``, where it is given.
    """
    old_commands = old_commands or {}
    names = {command["name"] for command in commands}
    commands += [{"name": n, "options": []} for n in old_commands if n not in names]
    for command in commands:
        if command["name"] in old_commands:
            command["deprecated"] = True
            command["replaced_by"] = old_commands[command["name"]]
        if removed_in is not None:
            for entry in (command, *command["options"]):
                if entry.get("deprecated"):
                    entry["removed_in"] = removed_in
    commands.sort(key=lambda x: x["name"])
    return {
        "schema": f"{project}-cli/1",
        "programs": [{"name": program, "commands": commands}],
    }


def read_argparse(
    parser: argparse.ArgumentParser,
    project: str,
    *,
    program: str | None = None,
    old_commands: Mapping[str, str] | None = None,
    removed_in: str | None = None,
) -> dict[str, Any]:
    """Read every argparse parser node, including root, admin and lifecycle.

    ``program`` overrides ``parser.prog`` when the latter has an unstable path.
    ``old_commands`` maps each command kept under an old name to the new one;
    ``removed_in`` is the release that removes the old names.
    Parent options are included on every executable descendant, once where a
    descendant defines one again (its definition holds). Aliases in a
    subparser's choices are each included as an invocable command name.
    """
    executable = program or parser.prog
    commands: list[dict[str, Any]] = []

    def visit(
        current: argparse.ArgumentParser,
        parts: tuple[str, ...],
        inherited: list[dict[str, Any]],
    ) -> None:
        own = _argparse_options(current)
        defined = {option["name"] for option in own}
        options = [o for o in inherited if o["name"] not in defined] + own
        commands.append(
            {
                "name": " ".join(parts) if parts else executable,
                "options": sorted(options, key=lambda x: x["name"]),
            }
        )
        for action in current._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, child in sorted(action.choices.items()):
                    visit(child, (*parts, name), options)

    visit(parser, (), [])
    return _tree(project, executable, commands, old_commands, removed_in)


def _typer_options(callback: Callable[..., Any] | None) -> list[dict[str, Any]]:
    """Inspect Typer OptionInfo/ArgumentInfo without importing Typer or Click."""
    if callback is None:
        return []
    try:
        annotations = get_type_hints(callback, include_extras=True)
    except (NameError, TypeError):
        annotations = {}
    options: list[dict[str, Any]] = []
    for parameter in inspect.signature(callback).parameters.values():
        if parameter.kind in (parameter.VAR_KEYWORD, parameter.VAR_POSITIONAL):
            continue
        annotation = annotations.get(parameter.name, parameter.annotation)
        metadata = (
            get_args(annotation)[1:] if get_origin(annotation) is Annotated else ()
        )
        annotation = get_args(annotation)[0] if metadata else annotation
        context_name = (
            annotation.__name__ if isinstance(annotation, type) else str(annotation)
        )
        if context_name.rsplit(".", 1)[-1] == "Context":
            # click/typer inject the context; it is not a command-line option.
            continue
        info = next(
            (
                item
                for item in metadata
                if type(item).__name__ in ("OptionInfo", "ArgumentInfo")
            ),
            None,
        )
        if info is None and type(parameter.default).__name__ in (
            "OptionInfo",
            "ArgumentInfo",
        ):
            info = parameter.default
        is_argument = type(info).__name__ == "ArgumentInfo"
        default = parameter.default
        if default is info or default is parameter.empty:
            default = getattr(info, "default", parameter.empty)
        required = default is parameter.empty or default is Ellipsis
        kind = _option_type(annotation)
        old_names = getattr(info, "old_names", {})
        words = parameter.name.replace("_", "-")
        if is_argument or (info is None and required):
            flags = [words]
        else:
            # A toggle is declared as `--series/--no-series`.
            declared = getattr(info, "param_decls", ()) or ()
            flags = [f.strip() for d in declared if d[:1] == "-" for f in d.split("/")]
            if not any(flag.startswith("--") for flag in flags):
                flags.append(f"--{words}")
                if kind == "boolean":  # Typer adds the pair itself
                    flags.append(f"--no-{words}")
        option: dict[str, Any] = {
            **_spelling(flags, old_names, boolean=kind == "boolean"),
            "type": kind,
            "required": required,
        }
        if option.get("name") == "--version" and getattr(info, "is_eager", False):
            # Like argparse's version action: prints and exits, not an option.
            continue
        options += _old_options(old_names, flags, option)
        if "name" not in option:
            continue
        if not required:
            option["default"] = _json_default(default)
        unit = getattr(info, "unit", None)
        if unit:
            option["unit"] = unit
        options.append(option)
    return options


def read_typer(
    app: Any,
    project: str,
    *,
    program: str,
    old_commands: Mapping[str, str] | None = None,
    removed_in: str | None = None,
) -> dict[str, Any]:
    """Read a Typer tree including callbacks, nested groups and all commands.

    A single Typer command without a callback is the bare executable. Typer's
    registration objects provide the callbacks/metadata; no help output is
    parsed, so the reader does not depend on console width or locale.
    ``old_commands`` and ``removed_in`` are ``read_argparse``'s.
    """
    commands: list[dict[str, Any]] = []
    single = (
        not app.registered_callback
        and len(app.registered_commands) == 1
        and not app.registered_groups
    )

    def visit(
        current: Any, parts: tuple[str, ...], inherited: list[dict[str, Any]]
    ) -> None:
        callback = getattr(current.registered_callback, "callback", None)
        options = inherited + _typer_options(callback)
        if not (single and not parts):
            commands.append(
                {
                    "name": " ".join(parts) if parts else program,
                    "options": sorted(options, key=lambda x: x["name"]),
                }
            )
        for command in current.registered_commands:
            fn = command.callback
            name = command.name or fn.__name__.replace("_", "-")
            child_parts = parts if single and not parts else (*parts, name)
            commands.append(
                {
                    "name": " ".join(child_parts) if child_parts else program,
                    "options": sorted(
                        options + _typer_options(fn), key=lambda x: x["name"]
                    ),
                }
            )
        for group in current.registered_groups:
            if not group.name:
                raise ValueError("A Typer group must have a CLI name")
            visit(group.typer_instance, (*parts, group.name), options)

    visit(app, (), [])
    return _tree(project, program, commands, old_commands, removed_in)


def read_cli(
    project: str,
    *,
    argparse_programs: Mapping[str, argparse.ArgumentParser] | None = None,
    typer_programs: Mapping[str, Any] | None = None,
    old_commands: Mapping[str, Mapping[str, str]] | None = None,
    removed_in: str | None = None,
) -> dict[str, Any]:
    """Collect separate executable trees into one project's own ``cli.json``.

    ``old_commands`` holds ``read_argparse``'s argument by the program's name;
    ``removed_in`` is one for the project.
    """
    old_commands = old_commands or {}
    argparse_programs = argparse_programs or {}
    typer_programs = typer_programs or {}
    overlap = argparse_programs.keys() & typer_programs.keys()
    if overlap:
        raise ValueError(f"CLI program registered twice: {sorted(overlap)}")
    programs = [
        read_argparse(
            parser,
            project,
            program=name,
            old_commands=old_commands.get(name),
            removed_in=removed_in,
        )["programs"][0]
        for name, parser in argparse_programs.items()
    ] + [
        read_typer(
            app,
            project,
            program=name,
            old_commands=old_commands.get(name),
            removed_in=removed_in,
        )["programs"][0]
        for name, app in typer_programs.items()
    ]
    return {
        "schema": f"{project}-cli/1",
        "programs": sorted(programs, key=lambda x: x["name"]),
    }


class _StableDefault:
    """Render arbitrary defaults by type, not a process-local memory address."""

    def __init__(self, value: Any) -> None:
        self.value = value

    def __repr__(self) -> str:
        value = self.value
        if value is None or type(value) in (str, bool, int, float, bytes):
            return repr(value)
        if isinstance(value, enum.Enum):
            return f"{type(value).__module__}.{type(value).__qualname__}.{value.name}"
        if isinstance(value, type):
            return f"{_module(value)}.{value.__qualname__}"
        if isinstance(value, dict):
            entries = sorted(
                (repr(_StableDefault(key)), repr(_StableDefault(item)))
                for key, item in value.items()
            )
            return "{" + ", ".join(f"{key}: {item}" for key, item in entries) + "}"
        if isinstance(value, (set, frozenset)):
            values = sorted(repr(_StableDefault(item)) for item in value)
            if not values:
                return "set()" if isinstance(value, set) else "frozenset()"
            items = "{" + ", ".join(values) + "}"
            return items if isinstance(value, set) else f"frozenset({items})"
        if isinstance(value, (tuple, list)):
            opening, closing = ("(", ")") if isinstance(value, tuple) else ("[", "]")
            elements = ", ".join(repr(_StableDefault(item)) for item in value)
            if isinstance(value, tuple) and len(value) == 1:
                elements += ","
            return opening + elements + closing
        kind = type(value)
        return f"<{_module(kind)}.{kind.__qualname__}>"


def _module(kind: type) -> str:
    """Return a class's module, the same on every Python version.

    Python 3.13 alone keeps the classes of ``pathlib`` in ``pathlib._local``.
    """
    return "pathlib" if kind.__module__ == "pathlib._local" else kind.__module__


def _annotation(value: Any) -> str:
    """Write an annotation in one form on every Python version.

    ``str(inspect.Signature)`` follows ``repr`` of the annotations, which changes
    between versions (``Optional[X]`` in 3.12, ``X | None`` since 3.14). Here a
    union is always ``X | Y``, at any depth, and ``typing.`` is never written.
    """
    if value is None or value is NoneType:
        return "None"
    if value is Ellipsis:
        return "..."
    if isinstance(value, str):
        return repr(value)
    if isinstance(value, ForwardRef):
        return repr(value.__forward_arg__)
    if isinstance(value, TypeAliasType):  # `type X = ...`; its repr has no fixed form
        return value.__name__
    if isinstance(value, list):  # the parameters of a Callable
        return "[" + ", ".join(_annotation(item) for item in value) + "]"
    origin, args = get_origin(value), get_args(value)
    if origin in (Union, types.UnionType):
        return " | ".join(_annotation(item) for item in args)
    if origin is Literal:
        return "Literal[" + ", ".join(repr(_StableDefault(a)) for a in args) + "]"
    if origin is Annotated:
        items = [_annotation(args[0]), *(repr(_StableDefault(a)) for a in args[1:])]
        return "Annotated[" + ", ".join(items) + "]"
    if origin is not None and args:
        name = (
            origin.__name__
            if isinstance(origin, TypeAliasType)
            else repr(value).partition("[")[0].removeprefix("typing.")
        )
        return f"{name}[{', '.join(_annotation(item) for item in args)}]"
    if isinstance(value, type) and origin is None:
        module = _module(value)
        prefix = "" if module in ("builtins", "typing") else f"{module}."
        return prefix + value.__qualname__
    return repr(value).removeprefix("typing.")


class _StableAnnotation:
    """An annotation that ``str(inspect.Signature)`` writes by `_annotation`."""

    def __init__(self, value: Any) -> None:
        self.value = value

    def __repr__(self) -> str:
        return _annotation(self.value)


def _signature(value: Any) -> str:
    """Render a signature without process addresses or the Python version's forms."""
    try:
        signature = inspect.signature(value, eval_str=True)
    except (NameError, ValueError, TypeError):
        try:
            signature = inspect.signature(value)
        except (ValueError, TypeError):
            return "class" if inspect.isclass(value) else "callable"
    empty = inspect.Signature.empty
    parameters = [
        param.replace(
            default=param.default
            if param.default is empty
            else _StableDefault(param.default),
            annotation=param.annotation
            if param.annotation is empty
            else _StableAnnotation(param.annotation),
        )
        for param in signature.parameters.values()
    ]
    returns = empty if inspect.isclass(value) else signature.return_annotation
    if returns is not empty:
        returns = _StableAnnotation(returns)
    rendered = str(signature.replace(parameters=parameters, return_annotation=returns))
    return f"class {rendered}" if inspect.isclass(value) else rendered


def read_library(
    package: Any, project: str, *, modules: Sequence[Any] = ()
) -> dict[str, Any]:
    """Snapshot a package's public API: its ``__all__`` and its public modules'.

    ``modules`` are the imported submodules the project names public (AGI-7.1);
    each has an ``__all__`` of its own.

    Classes have ``class (constructor signature)``; non-callable constants have
    ``constant: module.Type``. This avoids reading possibly secret constant
    values and distinguishes both from a function's callable signature.
    """
    library: dict[str, Any] = {
        "schema": f"{project}-library/1",
        "exports": _exports(package),
    }
    if modules:
        named = sorted(modules, key=lambda module: str(module.__name__))
        prefix = f"{package.__name__}."
        if not all(module.__name__.startswith(prefix) for module in named):
            raise ValueError(f"A public module is no submodule of {package.__name__}")
        library["modules"] = [
            {"name": module.__name__, "exports": _exports(module)} for module in named
        ]
    return library


def _exports(module: Any) -> list[dict[str, str]]:
    """Each name of a module's ``__all__`` with its signature, sorted."""
    names = list(module.__all__)
    if len(names) != len(set(names)):
        raise ValueError("Duplicate public name in __all__")
    exports = []
    for name in sorted(names):
        value = getattr(module, name)
        if get_origin(value) in (Union, types.UnionType):
            signature = "constant: typing.Union"  # one class since Python 3.14
        elif callable(value):
            signature = _signature(value)
        else:
            kind = type(value)
            signature = f"constant: {kind.__module__}.{kind.__qualname__}"
        exports.append({"name": name, "signature": signature})
    return exports


COMMAND_TIMEOUT = 60.0


def _run_command(argv: list[str]) -> str:
    """Run the project's public JSON CLI without a shell or human help text."""
    return subprocess.run(
        argv,
        check=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        timeout=COMMAND_TIMEOUT,
    ).stdout


def _catalog_document(stdout: str) -> dict[str, Any]:
    document = json.loads(stdout)
    if (
        isinstance(document, dict)
        and str(document.get("schema", "")).endswith("-result/1")
        and isinstance(document.get("result"), dict)
    ):
        document = document["result"]
    if not isinstance(document, dict) or not isinstance(document.get("commands"), list):
        raise ValueError("Expected a command-catalog document with commands")
    return document


def read_catalog(
    executable: Sequence[str],
    *,
    requires_command: bool = False,
    max_result_chars: int = DEFAULT_RESULT_CHARS,
    run: Callable[[list[str]], str] = _run_command,
) -> dict[str, Any]:
    """Assemble complete ``catalog.json`` from a tool's public JSON commands.

    Discover operation names through ``commands list`` first. Try the full
    schema only if the tool supports it; when its stdout exceeds DOC-1.7 or
    it is one page of more (``page.truncated``), fetch each operation with
    ``--command '<group> <verb>'`` instead. Preserve every
    original operation field (including extensions), and reject missing or
    mismatched operations rather than committing a partial catalog.
    ``executable`` may contain interpreter/module arguments (e.g. ``python -m
    package``). ``run`` is injectable for offline tests; the default uses
    ``subprocess.run`` and propagates command failures.
    """
    prefix = list(executable)
    listing = _catalog_document(run([*prefix, "commands", "list", "--json"]))
    names = [entry["name"] for entry in listing["commands"]]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate operation names in commands list")
    catalog: dict[str, Any] | None = None
    if not requires_command:
        stdout = run([*prefix, "commands", "schema", "--json"])
        if len(stdout) <= max_result_chars:
            catalog = _catalog_document(stdout)
            if (catalog.pop("page", None) or {}).get("truncated"):
                catalog = None
    if catalog is None:
        for name in names:
            response = _catalog_document(
                run([*prefix, "commands", "schema", "--command", name, "--json"])
            )
            response.pop("page", None)
            operations = response["commands"]
            if len(operations) != 1 or operations[0].get("name") != name:
                raise ValueError(f"Expected exactly the requested operation: {name}")
            if catalog is None:
                catalog = {**response, "commands": []}
            elif {
                key: value for key, value in response.items() if key != "commands"
            } != {key: value for key, value in catalog.items() if key != "commands"}:
                raise ValueError("Command catalog metadata differs between operations")
            catalog["commands"].append(operations[0])
    if catalog is None:
        raise ValueError("Empty command list cannot form a full catalog")
    if (catalog.get("tool"), catalog.get("version")) != (
        listing.get("tool"),
        listing.get("version"),
    ):
        raise ValueError("Catalog and command-list tool/version differ")
    if sorted(operation["name"] for operation in catalog["commands"]) != sorted(names):
        raise ValueError("Full catalog does not match commands list")
    catalog["commands"].sort(key=lambda operation: operation["name"])
    return catalog


def read_openapi(app: Any) -> dict[str, Any]:
    """Return the app's OpenAPI document unmodified (``app.openapi()`` or a dict).

    A deep copy through JSON, so the snapshot holds exactly what a client of
    ``/openapi.json`` reads; routes outside the schema belong to ``routes.json``.
    """
    document = app.openapi() if callable(getattr(app, "openapi", None)) else app
    if not isinstance(document, Mapping) or "paths" not in document:
        raise ValueError("Expected an OpenAPI document with paths")
    copy: dict[str, Any] = json.loads(json.dumps(document, allow_nan=False))
    return copy


def _route_entries(routes: Sequence[Any], prefix: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for route in routes:
        included = getattr(route, "original_router", None)
        if included is not None and hasattr(route, "include_context"):
            # FastAPI >= 0.16x keeps include_router() lazily as one route object.
            nested = prefix.rstrip("/") + (route.include_context.prefix or "")
            entries += _route_entries(list(included.routes), nested)
            continue
        kind_name = type(route).__name__
        path = prefix.rstrip("/") + (getattr(route, "path", "") or "")
        path = path or "/"
        entry: dict[str, Any] = {"path": path}
        name = getattr(route, "name", None)
        if name:
            entry["name"] = str(name)
        if kind_name in ("Mount", "Host"):
            entry["kind"] = "mount"
            entries.append(entry)
            children = getattr(route, "routes", None)
            if children:  # a sub-router; a mounted app (static files) has none
                entries += _route_entries(list(children), path)
        elif "WebSocket" in kind_name:
            entry["kind"] = "websocket"
            entries.append(entry)
        else:
            entry["kind"] = "http"
            entry["methods"] = sorted(getattr(route, "methods", None) or [])
            entries.append(entry)
    return entries


def read_routes(apps: Mapping[str, Any], project: str) -> dict[str, Any]:
    """Read every route of each ASGI app from its router, GUI pages included.

    ``apps`` maps a name (``api``, ``gui``) to a Starlette or FastAPI app or
    router; routes are read by duck typing (``path``, ``methods``, ``routes``),
    so the module never imports Starlette. A route hidden from OpenAPI
    (``include_in_schema=False``) is listed here like any other.
    """
    snapshot = []
    for name in sorted(apps):
        router = getattr(apps[name], "router", apps[name])
        routes = _route_entries(list(getattr(router, "routes", [])), "")
        routes.sort(
            key=lambda entry: (entry["path"], entry["kind"], entry.get("methods", []))
        )
        snapshot.append({"name": name, "routes": routes})
    return {"schema": f"{project}-routes/1", "apps": snapshot}


def _plain(value: Any) -> Any:
    """Convert a pydantic model or mapping to plain JSON data."""
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json", by_alias=True, exclude_none=True)
    return json.loads(json.dumps(value, allow_nan=False, default=str))


def read_mcp(tools: Sequence[Any], project: str) -> dict[str, Any]:
    """Read the MCP tool list an in-memory client sees (``list_tools().tools``).

    Keeps each tool's name, description, ``inputSchema`` and, when present,
    ``outputSchema`` and ``annotations``; sorted by name.
    """
    keep = ("name", "description", "inputSchema", "outputSchema", "annotations")
    entries = []
    for tool in tools:
        data = _plain(tool)
        if (
            not isinstance(data, dict)
            or "name" not in data
            or "inputSchema" not in data
        ):
            raise ValueError("Expected MCP tools with a name and an inputSchema")
        entries.append({key: data[key] for key in keep if data.get(key) is not None})
    names = [entry["name"] for entry in entries]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate MCP tool names")
    entries.sort(key=lambda entry: entry["name"])
    return {"schema": f"{project}-mcp/1", "tools": entries}


def read_config(
    document: str | Mapping[str, Any],
    project: str,
    *,
    placeholders: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Read configuration keys from ``config show --json`` (DEV-18.6), no secret.

    ``settings`` and ``credentials`` are lists there; ``keys`` and ``credentials`` as
    mappings by name, the form before standard 1.13, are read too.

    Run the tool with an empty, isolated configuration so every key is at its
    default; a key from any other source is refused. Each key keeps its default;
    each credential is ``{"secret": true}`` with no value, whatever its state, and
    with the ``files`` it names, the fixed key file and the variable of another one
    (DEV-13.1).
    ``placeholders`` names the machine's directories
    (``{"<data_dir>": "/tmp/x/data"}``) that string defaults are written with, the
    longest directory first and ``/`` between the parts, so the snapshot is the
    same on every machine. Where a system has one directory for two of them (macOS:
    data and state), the key's own name decides (``state_dir``: ``<state_dir>``),
    else the order given.
    """
    data = json.loads(document) if isinstance(document, str) else dict(document)
    if str(data.get("schema", "")).endswith("-result/1") and isinstance(
        data.get("result"), Mapping
    ):
        data = dict(data["result"])
    if isinstance(data.get("settings"), list):
        entries = {entry["key"]: entry for entry in data["settings"]}
    elif isinstance(data.get("keys"), Mapping):
        entries = dict(data["keys"])
    else:
        raise ValueError("Expected a config show document with settings")
    directories = sorted(
        (
            (text, str(path).rstrip("/\\"))
            for text, path in (placeholders or {}).items()
        ),
        key=lambda item: -len(item[1]),
    )

    def portable(value: Any, key: str) -> Any:
        if isinstance(value, list):
            return [portable(item, key) for item in value]
        if not isinstance(value, str):
            return value
        inside = [
            (text, value[len(path) :])
            for text, path in directories
            if value.startswith(path) and value[len(path) :][:1] in ("", "/", "\\")
        ]
        if not inside:
            return value
        rest = inside[0][1]
        same = [text for text, other in inside if other == rest]
        text = f"<{key}>" if f"<{key}>" in same else same[0]
        return text + rest.replace("\\", "/")

    keys: dict[str, Any] = {}
    for name, entry in entries.items():
        source = entry.get("source") if isinstance(entry, Mapping) else None
        if source != "default":
            raise ValueError(f"Key {name} comes from {source!r}, not its default")
        keys[name] = {
            "secret": False,
            "default": _plain(portable(entry.get("value"), name)),
        }
    credentials = data.get("credentials") or {}
    if isinstance(credentials, list) and all(
        isinstance(c, Mapping) for c in credentials
    ):
        credentials = {entry["name"]: entry for entry in credentials}
    for name in credentials:
        keys[name] = {"secret": True}
        entry = credentials[name] if isinstance(credentials, Mapping) else None
        if isinstance(entry, Mapping) and entry.get("files"):
            keys[name]["files"] = [str(file) for file in entry["files"]]
    return {"schema": f"{project}-config/1", "keys": dict(sorted(keys.items()))}


def read_calls(hook: Callable[[], Mapping[str, Any]], project: str) -> dict[str, Any]:
    """Read the project's stored command lines and REST calls of other tools.

    ``hook`` is the function the project names (for example the one that
    builds its stored analyses' command lines); it returns ``commands``, a list
    of ``{"producer", "line"}``, and ``rest``, a list of ``{"producer",
    "method", "path"}``. Both are sorted and duplicates dropped.
    """
    stored = hook()
    commands = {
        (str(item["producer"]), str(item["line"]))
        for item in stored.get("commands", [])
    }
    rest = {
        (str(item["producer"]), str(item["method"]).upper(), str(item["path"]))
        for item in stored.get("rest", [])
    }
    if any(not line.strip() for _, line in commands):
        raise ValueError("A stored command line is empty")
    if any(not path.startswith("/") for _, _, path in rest):
        raise ValueError("A stored REST path must start with /")
    return {
        "schema": f"{project}-calls/1",
        "commands": [{"producer": p, "line": line} for p, line in sorted(commands)],
        "rest": [
            {"producer": p, "method": method, "path": path}
            for p, method, path in sorted(rest)
        ],
    }


def write_interface(
    directory: Path,
    members: Mapping[str, Any],
    *,
    absent: Mapping[str, str],
) -> None:
    """Write the nine members of ``interface/`` and the absence README.

    Available members are JSON, unavailable ones are absent files documented
    with nonempty reasons. Never commit JSON absence markers. Repeated writes
    produce byte-identical UTF-8 files with sorted keys, LF and final newlines;
    native catalog operation objects are not modified by the writer.
    """
    if set(members) | set(absent) != _MEMBERS or set(members) & set(absent):
        raise ValueError("Every interface member must be available or absent")
    if any(not reason.strip() for reason in absent.values()):
        raise ValueError("Every unavailable member needs a nonempty reason")
    directory.mkdir(parents=True, exist_ok=True)
    for name in sorted(_MEMBERS):
        path = directory / name
        if name in absent:
            path.unlink(missing_ok=True)
        else:
            path.write_text(
                json.dumps(
                    members[name],
                    ensure_ascii=False,
                    sort_keys=True,
                    indent=2,
                    allow_nan=False,
                )
                + "\n",
                encoding="utf-8",
                newline="\n",
            )
    lines = [
        "# Interface snapshot",
        "",
        "Generated from the project's public interfaces.",
        "",
    ]
    if absent:
        lines += ["Unavailable members:", ""]
        lines += [f"- `{name}`: {absent[name]}" for name in sorted(absent)]
    else:
        lines.append("All members are available.")
    (directory / "README.md").write_text(
        "\n".join(lines) + "\n", encoding="utf-8", newline="\n"
    )
