"""Key files: their sources in order and what stops a server (DEV-13.1, AGI-6.13)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import platformdirs
import pytest
from platformdirs.macos import MacOS

import tuga
from tuga import TugaError, client_keys, credential, credential_source

FRONT, FRONT_NEW, OTHER = "a" * 64, "b" * 64, "c" * 64


def _file(path: Path, text: str, mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def _refused(tmp_path: Path, env: dict[str, str]) -> TugaError:
    with pytest.raises(TugaError) as caught:
        client_keys("gamma", environ=env, directory=tmp_path)
    return caught.value


def test_the_fixed_file_wins_over_the_named_one(tmp_path: Path) -> None:
    _file(tmp_path / "keys" / "gamma-front.key", f"latarnik {FRONT}\n")
    env = {"GAMMA_FRONT_KEY_FILE": str(_file(tmp_path / "x", f"other {OTHER}\n"))}
    keys = client_keys("gamma", environ=env, directory=tmp_path)
    assert keys is not None
    assert keys.names == ("latarnik",)


def test_the_named_file_alone_works(tmp_path: Path) -> None:
    env = {"GAMMA_FRONT_KEY_FILE": str(_file(tmp_path / "x", f"other {OTHER}\n"))}
    keys = client_keys("gamma", environ=env, directory=tmp_path)
    assert keys is not None
    assert keys.names == ("other",)


def test_without_a_file_a_server_has_no_clients_and_no_run_key(tmp_path: Path) -> None:
    assert client_keys("gamma", environ={}, directory=tmp_path) is None
    assert credential("gamma", "api", environ={}, directory=tmp_path) is None


@pytest.mark.parametrize("blank", ["", " "])
def test_a_variable_that_names_no_file_stops_the_start(
    tmp_path: Path, blank: str
) -> None:
    error = _refused(tmp_path, {"GAMMA_FRONT_KEY_FILE": blank})
    assert error.details == {
        "reason": "key_file_unnamed",
        "variable": "GAMMA_FRONT_KEY_FILE",
    }
    with pytest.raises(TugaError):
        credential(
            "gamma", "api", environ={"GAMMA_API_KEY_FILE": blank}, directory=tmp_path
        )


def test_a_server_that_needs_keys_does_not_start_without(tmp_path: Path) -> None:
    with pytest.raises(TugaError) as caught:
        client_keys("gamma", required=True, environ={}, directory=tmp_path)
    error = caught.value
    assert error.details["reason"] == "key_file_missing"
    assert "keys/gamma-front.key" in error.message
    assert "GAMMA_FRONT_KEY_FILE" in error.message
    _file(tmp_path / "keys" / "gamma-front.key", f"latarnik {FRONT}\n")
    keys = client_keys("gamma", required=True, environ={}, directory=tmp_path)
    assert keys.names == ("latarnik",)


def test_a_source_is_told_with_the_file_it_hides(tmp_path: Path) -> None:
    named = _file(tmp_path / "x", f"latarnik {FRONT_NEW}\n")
    env = {"GAMMA_FRONT_KEY_FILE": str(named)}
    files = ["keys/gamma-front.key", "GAMMA_FRONT_KEY_FILE"]

    def told(environ: dict[str, str]) -> dict[str, object]:
        return credential_source(
            "gamma", "front", environ=environ, directory=tmp_path
        ).to_dict()

    missing = {"state": "missing", "files": files, "source": None, "hidden": False}
    assert told({}) == missing
    present = {**missing, "state": "present"}
    assert told(env) == {**present, "source": files[1]}
    fixed = _file(tmp_path / "keys" / "gamma-front.key", f"latarnik {FRONT}\n")
    assert told({}) == {**present, "source": files[0]}
    assert told(env) == {**present, "source": files[0], "hidden": True}
    assert told({"GAMMA_FRONT_KEY_FILE": str(fixed)})["hidden"] is False
    keys = client_keys("gamma", environ=env, directory=tmp_path)
    assert keys is not None
    assert keys.source is not None
    assert (keys.source.path, keys.source.hidden) == (fixed, named)


def test_the_run_key_has_the_same_two_sources(tmp_path: Path) -> None:
    named = _file(tmp_path / "x", "from-the-named-file\n")
    env = {"GAMMA_API_KEY_FILE": str(named)}
    read = credential("gamma", "api", environ=env, directory=tmp_path)
    assert read == "from-the-named-file"
    _file(tmp_path / "keys" / "gamma-api.key", "fixed\n")
    assert credential("gamma", "api", environ=env, directory=tmp_path) == "fixed"


def test_a_credential_may_have_a_variable_of_its_own(tmp_path: Path) -> None:
    env = {"GAMMA_ADMIN_API_KEY_FILE": str(_file(tmp_path / "x", "operator\n"))}
    variable = "GAMMA_ADMIN_API_KEY"
    read = credential(
        "gamma", "admin", variable=variable, environ=env, directory=tmp_path
    )
    assert read == "operator"
    with pytest.raises(TugaError):
        credential("gamma", "admin", variable=variable, environ={variable: "v"})


@pytest.mark.parametrize("name", ["front", "api"])
def test_a_value_in_the_environment_stops_the_start_unechoed(
    tmp_path: Path, name: str
) -> None:
    variable = f"GAMMA_{name.upper()}_KEY"
    _file(tmp_path / "keys" / f"gamma-{name}.key", f"latarnik {FRONT}\n")
    with pytest.raises(TugaError) as caught:
        if name == "front":
            client_keys("gamma", environ={variable: OTHER}, directory=tmp_path)
        else:
            credential("gamma", "api", environ={variable: OTHER}, directory=tmp_path)
    error = caught.value
    assert error.code == "validation_error"
    assert error.details["reason"] == "credential_in_environment"
    assert f"gamma-{name}.key" in error.message
    assert f"{variable}_FILE" in error.message
    assert OTHER not in f"{error.message}{error.details}"


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("latarnik\n", 1),
        (f"{FRONT}\n", 1),
        (f"Latarnik {FRONT}\n", 1),
        (f"latarnik {FRONT[:-1]}\n", 1),
        (f"latarnik {FRONT.upper()}\n", 1),
        (f"latarnik {FRONT}\n\nother {FRONT}\n", 3),
        (f"a {FRONT}\na {FRONT_NEW}\na {OTHER}\n", 3),
    ],
)
def test_a_bad_line_is_named_and_not_quoted(
    tmp_path: Path, text: str, line: int
) -> None:
    _file(tmp_path / "keys" / "gamma-front.key", text)
    error = _refused(tmp_path, {})
    assert (error.code, error.details["line"]) == ("data_error", line)
    shown = f"{error.message}{error.details}".lower()
    assert not [key for key in (FRONT, FRONT[:-1], OTHER) if key in shown]


def test_a_file_that_cannot_be_used_never_means_no_check(tmp_path: Path) -> None:
    missing = _refused(tmp_path, {"GAMMA_FRONT_KEY_FILE": str(tmp_path / "gone")})
    assert missing.details["reason"] == "key_file_unreadable"
    fixed = _file(tmp_path / "keys" / "gamma-front.key", " \n")
    assert _refused(tmp_path, {}).details["reason"] == "key_file_malformed"
    fixed.write_bytes(b"latarnik \xff\xfe")
    assert _refused(tmp_path, {}).details["reason"] == "key_file_unreadable"
    fixed.unlink()
    fixed.symlink_to(tmp_path / "gone")
    assert _refused(tmp_path, {}).details["reason"] == "key_file_unreadable"


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
@pytest.mark.parametrize("mode", [0o644, 0o602, 0o660])
def test_a_file_open_to_others_stops_the_start(tmp_path: Path, mode: int) -> None:
    path = _file(tmp_path / "keys" / "gamma-front.key", f"latarnik {FRONT}\n", mode)
    assert _refused(tmp_path, {}).details["reason"] == "key_file_open"
    path.chmod(0o640)  # a container's group may read it
    assert client_keys("gamma", environ={}, directory=tmp_path) is not None


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX modes that bind"
)
def test_a_directory_that_refuses_is_no_missing_file(tmp_path: Path) -> None:
    keys = _file(tmp_path / "keys" / "gamma-front.key", f"latarnik {FRONT}\n").parent
    keys.chmod(0)
    try:
        assert _refused(tmp_path, {}).details["reason"] == "key_file_unreadable"
    finally:
        keys.chmod(0o700)


def test_both_keys_of_a_client_are_known_and_the_last_line_is_sent(
    tmp_path: Path,
) -> None:
    text = f"latarnik {FRONT}\nother {OTHER}\nlatarnik {FRONT_NEW}\n"
    _file(tmp_path / "keys" / "gamma-front.key", text)
    keys = client_keys("gamma", environ={}, directory=tmp_path)
    assert keys is not None
    old, new = keys.client_of(FRONT), keys.client_of(FRONT_NEW)
    assert old is not None
    assert new is not None
    assert (old.name, new.name) == ("latarnik", "latarnik")
    assert old != new  # each key is one client of its own (AGI-6.9)
    assert keys.client_of("d" * 64) is None
    assert keys.key_of("latarnik") == FRONT_NEW
    assert keys.key_of("nobody") is None
    assert not [key for key in (FRONT, FRONT_NEW, OTHER) if key in repr(keys)]


@pytest.mark.parametrize("xdg", [None, "/srv/config", "relative"])
def test_the_directory_is_platformdirs(
    monkeypatch: pytest.MonkeyPatch, xdg: str | None
) -> None:
    if xdg is None:
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", xdg)
    assert tuga.config_dir() == platformdirs.user_config_path("nogat")
    if os.name == "posix":  # what a server on a Mac reads, checked on Linux too
        monkeypatch.setattr("sys.platform", "darwin")
        assert tuga.config_dir() == MacOS("nogat").user_config_path
