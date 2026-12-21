"""Tests for setup, background sign-in rejections, unload and reload."""

from __future__ import annotations

import logging
import threading
from unittest.mock import patch

import pytest
from emerald_hws import (
    EmeraldApiError,
    EmeraldAuthError,
    EmeraldConnectionError,
    EmeraldTimeoutError,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntryState,
)
from homeassistant.helpers import issue_registry as ir

from custom_components.emeraldenergy.const import DOMAIN


def auth_error(evidence: str) -> EmeraldAuthError:
    """Build a rejection of the given kind."""
    return EmeraldAuthError("refused", status_code=401, auth_evidence=evidence)


def reauth_flows(entry, hass) -> list:
    """Return the entry's open reauth flows."""
    return list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


def own_issue(entry, hass):
    """Return this integration's repair issue for the entry, if raised."""
    return ir.async_get(hass).async_get_issue(DOMAIN, f"auth_failed_{entry.entry_id}")


async def setup(hass, entry) -> None:
    """Set the entry up and let everything settle."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def retry(hass, entry) -> None:
    """Run setup again as Home Assistant's retry timer does, without a reload."""
    entry.async_cancel_retry_setup()
    async with entry.setup_lock:
        await entry.async_setup(hass)
    await hass.async_block_till_done()


async def reject_in_background(hass, client, times: int = 1) -> None:
    """Report a rejection the way the library does: from its own threads."""
    threads = [
        threading.Thread(
            target=client.auth_error_callback, args=(auth_error("http_status"),)
        )
        for _ in range(times)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        await hass.async_add_executor_job(thread.join)
    await hass.async_block_till_done()


async def test_setup(hass, entry, cloud) -> None:
    """A working account loads with its entities."""
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("water_heater.emerald_sn1").state == "heat_pump"
    assert hass.states.get("sensor.emerald_sn1_daily_energy").state == "1.5"
    assert [c.connects for c in cloud.clients] == [1]


@pytest.mark.parametrize(
    "error",
    [
        EmeraldConnectionError("The MQTT broker refused the connection"),
        EmeraldTimeoutError("timed out"),
        EmeraldApiError("bad gateway", status_code=502),
    ],
)
async def test_setup_retries_without_traceback(
    hass, entry, cloud, caplog, error
) -> None:
    """Failures the library explains are retried quietly, then recover."""
    cloud.connect_error = error
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    # Home Assistant logs the full exception itself, but only at debug level.
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert not reauth_flows(entry, hass)
    assert own_issue(entry, hass) is None

    cloud.connect_error = None
    await retry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED


async def test_setup_unexpected_error_logs_traceback(
    hass, entry, cloud, caplog
) -> None:
    """An error that is not the library's own keeps its traceback."""
    cloud.connect_error = RuntimeError("awscrt broke")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert [r for r in caplog.records if r.levelno >= logging.ERROR and r.exc_info]


async def test_setup_awscrt_mismatch_is_permanent(hass, entry, cloud) -> None:
    """Two awscrt versions in one process cannot be retried away."""
    cloud.connect_error = AttributeError("no attribute '_certificate_source'")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_rejected_password(hass, entry, cloud) -> None:
    """A 401 asks for a password once, keeps retrying, and clears on success."""
    cloud.connect_error = auth_error("body_code")
    await setup(hass, entry)
    cloud.connect_error = auth_error("http_status")
    await retry(hass, entry)
    await retry(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert len(reauth_flows(entry, hass)) == 1
    # Home Assistant's own notice only, not ours as well.
    assert own_issue(entry, hass) is None

    cloud.connect_error = None
    await retry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert not reauth_flows(entry, hass)
    assert not ir.async_get(hass).issues


async def test_setup_weak_rejection(hass, entry, cloud) -> None:
    """A rejection seen during outages raises the repair issue, not a flow."""
    cloud.connect_error = auth_error("body_code")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert own_issue(entry, hass) is not None
    assert not reauth_flows(entry, hass)

    cloud.connect_error = None
    await retry(hass, entry)
    assert own_issue(entry, hass) is None


async def test_background_rejection_starts_one_flow(hass, entry, cloud) -> None:
    """Repeated rejections from other threads open a single flow."""
    await setup(hass, entry)
    await reject_in_background(hass, cloud.clients[0], times=5)
    await reject_in_background(hass, cloud.clients[0])
    assert len(reauth_flows(entry, hass)) == 1
    assert entry.state is ConfigEntryState.LOADED


async def test_background_rejection_during_reconfigure(hass, entry, cloud) -> None:
    """No second prompt while the user is already updating the account."""
    await setup(hass, entry)
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    await reject_in_background(hass, cloud.clients[0])
    assert not reauth_flows(entry, hass)


async def test_unload(hass, entry, cloud) -> None:
    """Unloading disconnects once, and late rejections are ignored."""
    await setup(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert cloud.clients[0].disconnects == 1
    assert entry.entry_id not in hass.data[DOMAIN]

    await reject_in_background(hass, cloud.clients[0])
    assert not reauth_flows(entry, hass)


async def test_reload(hass, entry, cloud) -> None:
    """Reloading swaps the client, and only the new one can ask for a password."""
    await setup(hass, entry)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    old, new = cloud.clients
    assert (old.disconnects, new.disconnects) == (1, 0)
    assert hass.data[DOMAIN][entry.entry_id]["instance"] is new

    await reject_in_background(hass, old)
    assert not reauth_flows(entry, hass)
    await reject_in_background(hass, new)
    assert len(reauth_flows(entry, hass)) == 1


async def test_failure_after_connecting_disconnects(hass, entry, cloud) -> None:
    """A setup that fails once connected does not leave the client running."""
    with patch.object(
        hass.config_entries, "async_forward_entry_setups", side_effect=RuntimeError
    ):
        await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert cloud.clients[0].disconnects == 1
    assert entry.entry_id not in hass.data[DOMAIN]
