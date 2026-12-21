"""Checks against the real emerald_hws and the files we ship."""

from __future__ import annotations

import ast
import json
from importlib.metadata import version
from pathlib import Path

from custom_components.emeraldenergy.helpers import create_hws

from .conftest import CONFIG

ROOT = Path(__file__).parent.parent
INTEGRATION = ROOT / "custom_components" / "emeraldenergy"


def test_real_client_accepts_our_arguments() -> None:
    """The fake client must not hide a changed constructor."""

    def on_auth_error(err) -> None:
        """Do nothing."""

    client = create_hws(CONFIG, on_auth_error)
    assert client.auth_error_callback is on_auth_error
    assert client.connection_timeout == 720 * 60


def test_pins_agree() -> None:
    """Every pin names the version under test."""
    pin = f"emerald_hws=={version('emerald_hws')}"
    manifest = json.loads((INTEGRATION / "manifest.json").read_text())
    assert manifest["requirements"] == [pin]
    for name in ("requirements.txt", "requirements_test.txt"):
        assert pin in (ROOT / name).read_text().splitlines()


def test_no_aws_sdk_imports() -> None:
    """emerald_hws no longer installs boto3, so we must not rely on it."""
    imported = set()
    for path in INTEGRATION.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level:
                imported.add(node.module.split(".")[0])
    assert "emerald_hws" in imported
    assert not imported & {"boto3", "botocore"}


def test_translations_match_strings() -> None:
    """English has to be kept in step by hand in a custom integration."""

    def keys(value, prefix=()):
        if not isinstance(value, dict):
            return {prefix}
        return {k for name in value for k in keys(value[name], (*prefix, name))}

    strings = json.loads((INTEGRATION / "strings.json").read_text())
    english = json.loads((INTEGRATION / "translations" / "en.json").read_text())
    assert keys(strings) == keys(english)
