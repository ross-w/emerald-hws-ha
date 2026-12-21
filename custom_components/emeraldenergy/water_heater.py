"""Implementation of the Water Heater type for Emerald HWS."""

import logging

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from emerald_hws import EmeraldError
from homeassistant import config_entries
from homeassistant.components.water_heater import (
    STATE_ECO,
    STATE_HEAT_PUMP,
    STATE_OFF,
    STATE_PERFORMANCE,
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
)
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    PRECISION_WHOLE,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import (
    DOMAIN,
)
from .helpers import signal_update

_LOGGER = logging.getLogger(__name__)


def _call_hws(action: str, func, *args) -> None:
    """Run a blocking emerald_hws control call, translating failures for HASS.

    Control commands are MQTT publishes that block until the broker acknowledges
    them. If the connection to the Emerald cloud has dropped, the publish is
    queued rather than delivered and the call raises TimeoutError after 20
    seconds. Let that surface as a HomeAssistantError so the service call fails
    cleanly instead of logging an unexpected-error traceback.
    """
    try:
        func(*args)
    except TimeoutError as err:
        raise HomeAssistantError(
            f"Timed out sending '{action}' to the Emerald hot water system. "
            "The connection to the Emerald cloud may be down; the command was "
            "not applied."
        ) from err
    except Exception as err:
        # Mostly EmeraldConnectionError, when the broker is unreachable or refuses
        # us, but anything else must fail the service call just as cleanly.
        raise HomeAssistantError(
            f"Failed to send '{action}' to the Emerald hot water system: {err}"
        ) from err


PLATFORM_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): cv.string,
        vol.Required(CONF_PASSWORD): cv.string,
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities,
):
    """Set up the Emerald HWS and populate all units on the account."""
    # Get the shared EmeraldHWS data from hass.data
    entry_data = hass.data[DOMAIN].get(config_entry.entry_id)
    if not entry_data:
        _LOGGER.error("No Emerald HWS data found in hass data")
        return False

    emerald_hws_instance = entry_data["instance"]

    # Fetch the list of hot water systems (UUIDs)
    hot_water_systems = await hass.async_add_executor_job(emerald_hws_instance.listHWS)

    # Create water heater entities for each hot water system
    water_heaters = [
        EmeraldWaterHeater(hass, emerald_hws_instance, hws_uuid, config_entry.entry_id)
        for hws_uuid in hot_water_systems
    ]

    # Add water heater entities to Home Assistant
    async_add_entities(water_heaters, True)

    return True


class EmeraldWaterHeater(WaterHeaterEntity):
    """Representation of a water heater."""

    def __init__(self, hass, emerald_hws_instance, hws_uuid, entry_id):
        """Initialize the water heater."""
        self._emerald_hws = emerald_hws_instance
        self._hass = hass
        self._hws_uuid = hws_uuid
        self._entry_id = entry_id
        gi = emerald_hws_instance.getInfo(hws_uuid)
        status = emerald_hws_instance.getFullStatus(hws_uuid)
        # Fall back rather than leaving these None: they land in the device
        # registry, which is last-write-wins across this entity and the energy
        # sensor sharing the same device -- a None from either would blank out
        # a value the other successfully set.
        self._serial_number = gi.get("serial_number") or hws_uuid
        self._brand = gi.get("brand") or "Emerald"
        self._name = f"{self._brand} {self._serial_number}"
        # Same identifiers as sensor.py's device_info so both entities group
        # under one device instead of two.
        self._attr_device_info = {
            "identifiers": {(DOMAIN, hws_uuid)},
            "name": self._name,
            "manufacturer": self._brand,
            "model": "Hot Water System",
            "serial_number": self._serial_number,
        }
        self._current_temperature = status.get("last_state").get("temp_current")
        self._target_temperature = status.get("last_state").get("temp_set")
        self._running = emerald_hws_instance.isOn(hws_uuid)
        self._current_mode = emerald_hws_instance.currentMode(hws_uuid)
        self._operation_list = [
            STATE_HEAT_PUMP,
            STATE_PERFORMANCE,
            STATE_ECO,
            STATE_OFF,
        ]
        self._is_heating = emerald_hws_instance.isHeating(hws_uuid)
        # Unrecognised modes already warned about; see modeToOpState.
        self._warned_modes = set()
        self._attr_icon = "mdi:water-boiler"
        self._attr_precision = PRECISION_WHOLE

    @property
    def supported_features(self) -> int:
        """Return the list of supported features."""
        return WaterHeaterEntityFeature.OPERATION_MODE

    @property
    def name(self) -> str:
        """Return the name of the water heater."""
        return self._name

    @property
    def unique_id(self) -> str:
        """Return a unique ID for the water heater."""
        return f"{DOMAIN}_{self._hws_uuid}"

    @property
    def current_operation(self):
        """Return current operating mode."""
        if not self._running:
            return STATE_OFF
        else:
            return self.modeToOpState(self._current_mode)

    @property
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._current_temperature

    @property
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        return self._target_temperature

    @property
    def native_temperature_unit(self) -> str:
        """Return the temperature unit."""
        return UnitOfTemperature.CELSIUS

    # Home Assistant before 2026.11 only reads the names below, not the native_
    # ones above. Newer versions read native_ and log a deprecation warning for a
    # class overriding these names, unless the same class also defines the native_
    # names, as this one does. Remove these once hacs.json requires 2026.11+.
    @property
    def current_temperature(self) -> float | None:
        """Return the current temperature (Home Assistant < 2026.11)."""
        return self.native_current_temperature

    @property
    def target_temperature(self) -> float | None:
        """Return the target temperature (Home Assistant < 2026.11)."""
        return self.native_target_temperature

    @property
    def temperature_unit(self) -> str:
        """Return the temperature unit (Home Assistant < 2026.11)."""
        return self.native_temperature_unit

    @property
    def operation_list(self) -> list[str]:
        """Return list of possible operation modes."""
        return self._operation_list

    @property
    def extra_state_attributes(self):
        """Return additional state attributes."""
        attrs = super().extra_state_attributes or {}
        attrs["is_heating"] = self._is_heating

        current = self._current_temperature
        target = self._target_temperature
        if current is not None and target is not None:
            # Tank capacity is not returned by the API; derive it the same way the
            # Emerald app does: each degree below target costs ~2.3% capacity, and
            # the app displays the result snapped to the nearest 20% step.
            raw = 100 - 2.3 * (target - current)
            clamped = max(0.0, min(100.0, raw))
            attrs["tank_capacity_percent"] = int(round(clamped))
            attrs["tank_capacity_percent_rounded"] = int(round(clamped / 20) * 20)

        return attrs

    def modeToOpState(self, mode):
        """Return the HASS state given an Emerald internal int state."""
        if mode == 1:
            return STATE_HEAT_PUMP
        elif mode == 0:
            return STATE_PERFORMANCE
        elif mode == 2:
            return STATE_ECO
        # None -> HA reports the state as "unknown" (WaterHeaterEntity's state
        # allows str | None), which is honest about not knowing the mode.
        # Guessing a real operation here would let a user act on a mode the
        # unit may not actually be in.
        if mode not in self._warned_modes:
            # current_operation reads this on every state write and every poll,
            # so warning unconditionally would repeat for as long as the unit
            # stays in the mode. Once per distinct value is enough to diagnose.
            self._warned_modes.add(mode)
            _LOGGER.warning("emeraldhws: unknown mode %r for %s", mode, self._name)
        return None

    def set_operation_mode(self, operation_mode: str) -> None:
        """Set the internal state given a HASS state."""
        _LOGGER.info(f"emeraldhws: setting operation mode to {operation_mode}")
        if self._running:
            if operation_mode == STATE_OFF:
                _call_hws("turn off", self._emerald_hws.turnOff, self._hws_uuid)
        else:
            if operation_mode != STATE_OFF:
                _call_hws("turn on", self._emerald_hws.turnOn, self._hws_uuid)

        if operation_mode == STATE_PERFORMANCE:
            _call_hws("boost mode", self._emerald_hws.setBoostMode, self._hws_uuid)
        if operation_mode == STATE_ECO:
            _call_hws("quiet mode", self._emerald_hws.setQuietMode, self._hws_uuid)
        if operation_mode == STATE_HEAT_PUMP:
            _call_hws("normal mode", self._emerald_hws.setNormalMode, self._hws_uuid)

    async def async_set_operation_mode(self, operation_mode):
        """Schedule the sync function to set the operation mode."""
        await self._hass.async_add_executor_job(self.set_operation_mode, operation_mode)

    async def async_turn_on(self):
        """Turn on the Emerald unit."""
        await self._hass.async_add_executor_job(
            _call_hws, "turn on", self._emerald_hws.turnOn, self._hws_uuid
        )

    async def async_turn_off(self):
        """Turn off the Emerald unit."""
        await self._hass.async_add_executor_job(
            _call_hws, "turn off", self._emerald_hws.turnOff, self._hws_uuid
        )

    async def async_added_to_hass(self) -> None:
        """Connect to the shared dispatcher signal for this config entry."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal_update(self._entry_id), self._handle_update
            )
        )

    @callback
    def _handle_update(self) -> None:
        """Schedule a state update when the dispatcher signal fires.

        dispatcher_send hands this to hass.loop.call_soon_threadsafe, so this
        always runs on the event loop, not the emerald_hws MQTT thread -- no
        lock or hass-is-None guard needed, unlike the old CallbackDispatcher.
        """
        self.async_schedule_update_ha_state(True)

    def update(self):
        """Update with values from HWS."""
        _LOGGER.info("emeraldhws: updating internal state from module")
        try:
            state = self._emerald_hws.getFullStatus(self._hws_uuid)

            if state is not None:
                self._current_temperature = state.get("last_state").get("temp_current")
                self._target_temperature = state.get("last_state").get("temp_set")
                self._running = self._emerald_hws.isOn(self._hws_uuid)
                self._current_mode = self._emerald_hws.currentMode(self._hws_uuid)
                self._is_heating = self._emerald_hws.isHeating(self._hws_uuid)
        except EmeraldError as err:
            # Status reads connect first if the client is not set up, and raise if
            # that fails. Logged on the first failure only, not on every poll.
            if self._attr_available:
                _LOGGER.warning("Lost contact with %s: %s", self._name, err)
            self._attr_available = False
            return

        if not self._attr_available:
            _LOGGER.info("Contact with %s restored", self._name)
        self._attr_available = True

    async def async_update(self) -> None:
        """Update the water heater state."""
        await self._hass.async_add_executor_job(self.update)
