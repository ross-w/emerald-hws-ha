"""Tests for how the entities handle a lost connection."""

from __future__ import annotations

import pytest
from emerald_hws import EmeraldConnectionError
from homeassistant.exceptions import HomeAssistantError

HEATER = "water_heater.emerald_sn1"
SENSOR = "sensor.emerald_sn1_daily_energy"


async def test_failed_reads(hass, entry, cloud, caplog) -> None:
    """Entities go unavailable, say so once each, and recover."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    async def push_update() -> None:
        await hass.async_add_executor_job(cloud.clients[0].update_callback)
        await hass.async_block_till_done()

    cloud.read_error = EmeraldConnectionError("refused")
    await push_update()
    await push_update()
    assert hass.states.get(HEATER).state == "unavailable"
    assert hass.states.get(SENSOR).state == "unavailable"
    assert caplog.text.count("Lost contact with") == 2
    assert "Traceback" not in caplog.text

    cloud.read_error = None
    await push_update()
    assert hass.states.get(HEATER).state == "heat_pump"
    assert hass.states.get(SENSOR).state == "1.5"


async def test_failed_control(hass, entry, cloud) -> None:
    """A command the broker refuses fails the service call cleanly."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cloud.control_error = EmeraldConnectionError("MQTT connection unavailable")
    with pytest.raises(HomeAssistantError, match="MQTT connection unavailable"):
        await hass.services.async_call(
            "water_heater",
            "set_operation_mode",
            {"entity_id": HEATER, "operation_mode": "off"},
            blocking=True,
        )
