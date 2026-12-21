"""Shared fixtures: a fake emerald_hws client and a config entry using it."""

from __future__ import annotations

import copy
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.emeraldenergy.const import DOMAIN

HWS_ID = "hws-1"
CONFIG = {
    "username": "user@example.com",
    "password": "old-password",
    "connection_timeout": 720,
    "health_check": 60,
    "enable_energy_monitoring": True,
}
STATUS = {
    "id": HWS_ID,
    "serial_number": "SN1",
    "brand": "Emerald",
    "last_state": {"temp_current": 50, "temp_set": 60, "switch": 1, "mode": 1},
}


class FakeCloud:
    """What the fake clients see, and a record of the clients created."""

    def __init__(self) -> None:
        """Start with everything working."""
        self.clients: list[FakeHWS] = []
        self.connect_error: BaseException | None = None
        self.login_error: BaseException | None = None
        self.read_error: BaseException | None = None
        self.control_error: BaseException | None = None


class FakeHWS:
    """Stand-in for EmeraldHWS with the methods the integration calls."""

    cloud: FakeCloud

    def __init__(self, email, password, *, auth_error_callback=None, **kwargs) -> None:
        """Record the client."""
        self.email = email
        self.password = password
        self.auth_error_callback = auth_error_callback
        self.kwargs = kwargs
        self.connects = 0
        self.disconnects = 0
        self.update_callback = None
        self.cloud.clients.append(self)

    def connect(self):
        """Connect, or fail as told to."""
        self.connects += 1
        if self.cloud.connect_error:
            raise self.cloud.connect_error

    def disconnect(self):
        """Count disconnects."""
        self.disconnects += 1

    def getLoginToken(self):
        """Sign in, or fail as told to."""
        if self.cloud.login_error:
            raise self.cloud.login_error
        return True

    def replaceCallback(self, update_callback):
        """Store the update callback."""
        self.update_callback = update_callback

    def listHWS(self):
        """List the one unit."""
        return [HWS_ID]

    def getFullStatus(self, _id):
        """Return the status, or fail as told to."""
        if self.cloud.read_error:
            raise self.cloud.read_error
        return copy.deepcopy(STATUS)

    getInfo = getFullStatus

    def isOn(self, _id):
        """Report on."""
        return bool(self.getFullStatus(_id))

    def isHeating(self, _id):
        """Report heating."""
        return bool(self.getFullStatus(_id))

    def currentMode(self, _id):
        """Report normal mode."""
        return self.getFullStatus(_id)["last_state"]["mode"]

    def getDailyEnergyUsage(self, _id):
        """Report some energy."""
        self.getFullStatus(_id)
        return 1.5

    def turnOff(self, _id):
        """Turn off, or fail as told to."""
        if self.cloud.control_error:
            raise self.cloud.control_error


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Let Home Assistant load this integration."""


@pytest.fixture
def cloud():
    """Replace the real client with the fake one."""
    state = FakeCloud()
    fake = type("BoundFakeHWS", (FakeHWS,), {"cloud": state})
    with patch("custom_components.emeraldenergy.helpers.EmeraldHWS", fake):
        yield state


@pytest.fixture
def entry(hass, cloud):
    """Return a config entry that has not been set up."""
    mock = MockConfigEntry(domain=DOMAIN, title="Emerald HWS", data=dict(CONFIG))
    mock.add_to_hass(hass)
    return mock
