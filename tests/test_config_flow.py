"""Tests for the reauth flow."""

from __future__ import annotations

import pytest
from emerald_hws import EmeraldAuthError, EmeraldConnectionError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType

from .conftest import CONFIG


async def test_reauth(hass, entry, cloud) -> None:
    """A new password is saved, and the entry reloads with it."""
    cloud.connect_error = EmeraldAuthError(
        "refused", status_code=401, auth_evidence="http_status"
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_confirm"

    cloud.connect_error = None
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"password": "new-password"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == {**CONFIG, "password": "new-password"}
    assert entry.state is ConfigEntryState.LOADED
    assert cloud.clients[-1].password == "new-password"
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (EmeraldAuthError("refused", status_code=401), "invalid_auth"),
        (EmeraldConnectionError("offline"), "cannot_connect"),
        (RuntimeError("bug"), "unknown"),
    ],
)
async def test_reauth_errors(hass, entry, cloud, error, shown) -> None:
    """A failed check shows why, saves nothing, and can be tried again."""
    result = await entry.start_reauth_flow(hass)
    assert result["description_placeholders"]["account"] == CONFIG["username"]

    cloud.login_error = error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": shown}
    assert entry.data == CONFIG

    cloud.login_error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "right"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
