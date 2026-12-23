"""The address table of a deployment's computations (Nogat DEV-18.1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tuga import TugaError
from tuga.client import Address, services

TABLE = """
[nogat]
data_dir = "/srv/data"

[nogat.services.hydrolog]
tool = "hydrolog"
url = "https://hydrolog.example.org"

[nogat.services.hydrolog-analyses]
tool = "hydrolog"
url = "http://127.0.0.1:8071/analyses/"
"""


def test_a_service_is_found_by_its_name(tmp_path: Path) -> None:
    (tmp_path / "nogat.toml").write_text(TABLE, encoding="utf-8")
    table = services(environ={}, directory=tmp_path)
    assert table["hydrolog"].url == "https://hydrolog.example.org"
    assert table["hydrolog-analyses"] == Address(
        "hydrolog-analyses", "hydrolog", "http://127.0.0.1:8071/analyses"
    )


def test_nogat_config_names_another_file(tmp_path: Path) -> None:
    (tmp_path / "nogat.toml").write_text(TABLE, encoding="utf-8")
    other = tmp_path / "other.toml"
    other.write_text("[hydrolog]\nroot = '/srv'\n", encoding="utf-8")
    env = {"NOGAT_CONFIG": str(other)}
    assert services(environ=env, directory=tmp_path) == {}
    other.unlink()
    with pytest.raises(TugaError) as caught:
        services(environ=env, directory=tmp_path)
    assert caught.value.details["reason"] == "settings_unreadable"


def test_without_settings_there_is_no_service(tmp_path: Path) -> None:
    assert services(environ={}, directory=tmp_path) == {}


@pytest.mark.parametrize(
    "entry",
    [
        '"https://h.example"',
        '{url = "https://h.example"}',
        '{tool = "gamma", url = "https://h.example", timeout = 3}',
        '{tool = "../gamma", url = "https://h.example"}',
        '{tool = "gamma", url = 8071}',
        '{tool = "gamma", url = "h.example"}',
        '{tool = "gamma", url = "ftp://h.example"}',
        '{tool = "gamma", url = "https://me:hunter2@h.example"}',
        '{tool = "gamma", url = "https://h.example/?token=hunter2"}',
        '{tool = "gamma", url = "https://h.example/#hunter2"}',
        '{tool = "gamma", url = "https://h.example:port"}',
        '{tool = "gamma", url = "https://h.example:99999"}',
        '{tool = "gamma", url = "https://[::1"}',
        '{tool = "gamma", url = "https://"}',
    ],
)
def test_a_bad_entry_is_named_and_not_quoted(tmp_path: Path, entry: str) -> None:
    text = f"[nogat.services]\ngamma = {entry}\n"
    (tmp_path / "nogat.toml").write_text(text, encoding="utf-8")
    with pytest.raises(TugaError) as caught:
        services(environ={}, directory=tmp_path)
    error = caught.value
    assert error.code == "validation_error"
    assert error.details["reason"] == "malformed_services"
    assert error.details["key"] == "nogat.services.gamma"
    assert "hunter2" not in f"{error.message}{error.details}"


@pytest.mark.parametrize("text", ["[nogat\n", "[nogat]\nservices = 3\n"])
def test_a_bad_file_stops_the_caller(tmp_path: Path, text: str) -> None:
    (tmp_path / "nogat.toml").write_text(text, encoding="utf-8")
    with pytest.raises(TugaError) as caught:
        services(environ={}, directory=tmp_path)
    assert caught.value.code == "validation_error"
