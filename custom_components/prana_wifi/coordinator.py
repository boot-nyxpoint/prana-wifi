"""Coordinator for prana_wifi integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
import logging

from aiohttp import ClientSession

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    PranaDevice,
    PranaWifiAuthError,
    PranaWifiClient,
    PranaWifiConnectionError,
    PranaWifiUnsupportedBrightnessError,
    PranaWifiUnsupportedPresetError,
    PranaWifiUnsupportedSpeedError,
)
from .const import (
    DEFAULT_MAX_SPEED,
    PRESET_AUTO,
    PRESET_AUTO_PLUS,
    PRESET_BOOST,
    PRESET_BOUND,
    PRESET_HEATING,
    PRESET_NIGHT,
    SOURCE_CLOUD,
    SOURCE_LOCAL,
)
from .local import (
    FAN_BOUNDED,
    FAN_EXTRACT,
    FAN_SUPPLY,
    PranaLocalClient,
    PranaLocalError,
)
from .push import PranaCloudPush
from .state import PranaState

_LOGGER = logging.getLogger(__name__)

LOCAL_SCAN_INTERVAL = timedelta(seconds=10)
# In cloud mode: how often the local API is tried again, and how often the
# cloud is polled while it does not push updates.
CLOUD_SCAN_INTERVAL = timedelta(seconds=60)
# Consecutive failed local polls before switching to the cloud.
LOCAL_MAX_FAILURES = 3

# Modes that turn each other off.
EXCLUSIVE_MODES = (PRESET_NIGHT, PRESET_BOOST, PRESET_AUTO, PRESET_AUTO_PLUS)
AUTO_MODES = (PRESET_AUTO, PRESET_AUTO_PLUS)
# Local API names of the modes that are called differently there.
LOCAL_SWITCHES = {PRESET_HEATING: "heater"}

CLOUD_ERRORS = (
    PranaWifiAuthError,
    PranaWifiConnectionError,
    PranaWifiUnsupportedBrightnessError,
    PranaWifiUnsupportedPresetError,
    PranaWifiUnsupportedSpeedError,
)

type LocalCommand = Callable[[PranaLocalClient], Awaitable[None]]
type CloudCommand = Callable[[], Awaitable[object]]


class PranaCoordinator(DataUpdateCoordinator[PranaState]):
    """Keep the state of a Prana device, over the local API when possible.

    The device is polled over its local API. When that fails, the state comes
    from the cloud and commands go through it, until the local API answers again.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        session: ClientSession,
        client: PranaWifiClient,
        push: PranaCloudPush,
        device: PranaDevice,
        host: str | None,
        cloud_state: PranaState | None,
        store_devices: Callable[[], None],
    ) -> None:
        """Initialize the coordinator.

        `cloud_state` is a state just fetched; `store_devices` keeps what the
        local API tells about the device.
        """
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=device.name,
            update_interval=CLOUD_SCAN_INTERVAL,
        )
        self.client = client
        self.device = device
        self.source = SOURCE_LOCAL if host else SOURCE_CLOUD
        self.max_speed = DEFAULT_MAX_SPEED
        self._session = session
        self._push = push
        self._store_devices = store_devices
        self._local = PranaLocalClient(session, host) if host else None
        self._local_failures = 0
        self._local_state: PranaState | None = None
        # The last local state without night or boost, to return to from them.
        self._resume_state: PranaState | None = None
        self._cloud_state = cloud_state
        # Whether the cloud state was fetched since the last poll.
        self._cloud_fresh = cloud_state is not None

    @callback
    def async_set_host(self, host: str) -> None:
        """Use the local API at a new address."""
        if self._local is not None and self._local.host == host:
            return
        self._local = PranaLocalClient(self._session, host)
        self._local_failures = 0
        self.hass.async_create_background_task(
            self.async_request_refresh(), f"prana_wifi refresh {self.name}"
        )

    async def async_shutdown(self) -> None:
        """Stop the cloud updates along with the polling."""
        self._push.unsubscribe(self.device.device_id)
        await super().async_shutdown()

    async def _async_update_data(self) -> PranaState:
        """Fetch the state over the local API, or from the cloud."""
        if self._local is not None:
            try:
                state = await self._local.get_state()
            except PranaLocalError as err:
                self._local_failures += 1
                if self.source == SOURCE_LOCAL:
                    if (
                        self.data is not None
                        and self._local_failures < LOCAL_MAX_FAILURES
                    ):
                        _LOGGER.debug("%s: local poll failed: %s", self.name, err)
                        return self.data
                    _LOGGER.info(
                        "%s: local API unreachable, using the cloud: %s", self.name, err
                    )
            else:
                if self.source != SOURCE_LOCAL or self._local_state is None:
                    _LOGGER.info(
                        "%s: using the local API at %s", self.name, self._local.host
                    )
                self._local_failures = 0
                self._local_state = state
                told = (state.auto_plus is not None, state.inside_t_2 is not None)
                device = self.device
                if not device.local or told != (device.auto_plus, device.inside_t_2):
                    device.auto_plus, device.inside_t_2 = told
                    device.local = True
                    self._store_devices()
                if state.night is False and state.boost is False:
                    self._resume_state = state
                self._cloud_fresh = False
                if state.max_speed:
                    self.max_speed = state.max_speed
                # Old firmware does not report every mode; the cloud does.
                self._use(SOURCE_LOCAL, cloud=state.night is None or state.boost is None)
                return self._merge(state)

        self._use(SOURCE_CLOUD, cloud=True)
        # The cloud is polled only while it does not push its updates.
        if self._cloud_state is None or not (
            self._cloud_fresh or self._push.connected
        ):
            try:
                self._cloud_state = await self.client.get_state(self.device.device_id)
            except (PranaWifiAuthError, PranaWifiConnectionError) as err:
                raise UpdateFailed(f"Error communicating with API: {err}") from err
            if self._cloud_state is None:
                raise UpdateFailed("The cloud has no state for the device")
        self._cloud_fresh = False
        return self._clamp(self._cloud_state)

    def _use(self, source: str, *, cloud: bool) -> None:
        """Switch the connection, with or without cloud updates."""
        self.source = source
        # A local API that did not answer yet, or only just stopped answering,
        # is tried again soon.
        retry_soon = (
            self._local is not None and self._local_failures < LOCAL_MAX_FAILURES
        )
        self.update_interval = (
            LOCAL_SCAN_INTERVAL
            if source == SOURCE_LOCAL or retry_soon
            else CLOUD_SCAN_INTERVAL
        )
        if cloud:
            self._push.subscribe(self.device.device_id, self._handle_push)
        else:
            self._push.unsubscribe(self.device.device_id)

    @callback
    def _handle_push(self, state: PranaState) -> None:
        """Handle a state pushed by the cloud."""
        self._cloud_state = state
        if self.source == SOURCE_CLOUD:
            self._publish(self._clamp(state))
        elif self._local_state is not None:
            self._publish(self._merge(self._local_state))

    def _publish(self, state: PranaState) -> None:
        """Update the entities without rescheduling the next poll."""
        self.data = state
        self.last_update_success = True
        self.async_update_listeners()

    def _merge(self, state: PranaState) -> PranaState:
        """Fill what the local API does not report from the cloud state."""
        cloud = self._cloud_state
        if cloud is not None and (state.night is None or state.boost is None):
            state = replace(
                state,
                night=cloud.night if state.night is None else state.night,
                boost=cloud.boost if state.boost is None else state.boost,
            )
        return self._clamp(state)

    def _clamp(self, state: PranaState) -> PranaState:
        """Limit the speeds to the highest one the entities offer."""
        if state.input_speed <= self.max_speed and state.output_speed <= self.max_speed:
            return state
        return replace(
            state,
            input_speed=min(state.input_speed, self.max_speed),
            output_speed=min(state.output_speed, self.max_speed),
        )

    async def _async_send(
        self,
        local: LocalCommand | None,
        cloud: CloudCommand,
        expect: Callable[[PranaState], PranaState],
    ) -> None:
        """Send a command over the local API, or through the cloud if that fails.

        `expect` returns the state the command leads to; entities show it
        until the device reports its own.
        """
        before = self.data
        if before is not None:
            self._publish(expect(before))
        if local is not None and self._local is not None and self.source == SOURCE_LOCAL:
            try:
                await local(self._local)
            except PranaLocalError as err:
                _LOGGER.debug("%s: local command failed, using the cloud: %s", self.name, err)
            else:
                await self.async_refresh()
                return
        try:
            await cloud()
        except CLOUD_ERRORS as err:
            if before is not None:
                self._publish(before)
            raise HomeAssistantError(f"{self.name}: command failed: {err}") from err
        if self._cloud_state is not None:
            self._cloud_state = expect(self._cloud_state)

    def _fans(self, state: PranaState | None) -> tuple[str, ...]:
        """Return the local API fans that drive both motors."""
        if state is not None and state.bound:
            return (FAN_BOUNDED,)
        return (FAN_SUPPLY, FAN_EXTRACT)

    async def async_set_power(self, on: bool) -> None:
        """Turn the device on or off."""
        state = self.data
        device_id = self.device.device_id

        async def local(api: PranaLocalClient) -> None:
            for fan in self._fans(state):
                await api.set_fan_on(fan, on)

        await self._async_send(
            local,
            lambda: self.client.turn_on(device_id) if on else self.client.turn_off(device_id),
            lambda expected: replace(expected, on=on),
        )

    async def async_set_speed(self, speed: int) -> None:
        """Set the speed of both fans; 0 turns the device off."""
        if speed == 0:
            await self.async_set_power(False)
            return
        state = self.data

        async def local(api: PranaLocalClient) -> None:
            for fan in self._fans(state):
                if state is None or not (
                    state.output_on if fan == FAN_EXTRACT else state.input_on
                ):
                    await api.set_fan_on(fan, True)
                await api.set_speed(fan, speed)

        await self._async_send(
            local,
            lambda: self.client.set_speed(self.device.device_id, speed),
            lambda expected: replace(
                expected,
                on=True,
                input_on=True,
                input_speed=speed,
                output_on=True,
                output_speed=speed,
            ),
        )

    async def async_set_fan_speed(self, fan: str, speed: int) -> None:
        """Set the speed of the supply or the extract fan; 0 turns it off."""
        state = self.data
        bound = state is not None and state.bound
        supply = fan == FAN_SUPPLY
        target = FAN_BOUNDED if bound else fan

        async def local(api: PranaLocalClient) -> None:
            if speed == 0:
                await api.set_fan_on(target, False)
                return
            if state is None or not (state.input_on if supply else state.output_on):
                await api.set_fan_on(target, True)
            await api.set_speed(target, speed)

        def expect(expected: PranaState) -> PranaState:
            if bound or supply:
                expected = replace(expected, input_on=speed > 0, input_speed=speed)
            if bound or not supply:
                expected = replace(expected, output_on=speed > 0, output_speed=speed)
            return expected

        set_cloud_speed = self.client.set_in_speed if supply else self.client.set_out_speed
        await self._async_send(
            local, lambda: set_cloud_speed(self.device.device_id, speed), expect
        )

    async def async_set_mode(self, mode: str, on: bool) -> None:
        """Turn one of the modes (the PRESET_* constants) on or off."""
        state = self.data
        if (
            mode == PRESET_BOUND
            and on
            and state is not None
            and (state.auto or state.auto_plus)
        ):
            # The device sets the speeds itself then, and unbinds the fans
            # again within a second.
            raise HomeAssistantError(
                f"{self.name}: the fans cannot be bound while an automatic mode is on"
            )
        # Old firmware does not report every mode; those go through the cloud.
        reported = (
            self._local_state is not None
            and getattr(self._local_state, mode) is not None
        )

        async def local(api: PranaLocalClient) -> None:
            # Firmware 49 toggles the automatic modes whatever value it is sent:
            # nothing is sent for a mode that is in the wanted state already.
            current = await api.get_state()
            if bool(getattr(current, mode)) == on:
                return
            if mode not in (PRESET_NIGHT, PRESET_BOOST):
                await api.set_switch(LOCAL_SWITCHES.get(mode, mode), on)
            elif on:
                await self._async_enter_mode(api, current, mode)
            else:
                await self._async_leave_mode(api, current)

        async def cloud() -> None:
            # The cloud can only toggle a mode.
            if state is None or bool(getattr(state, mode)) != on:
                await self.client.set_preset(self.device.device_id, mode)

        def expect(expected: PranaState) -> PranaState:
            if on and mode in EXCLUSIVE_MODES:
                return replace(
                    expected, on=True, **{other: other == mode for other in EXCLUSIVE_MODES}
                )
            return replace(expected, **{mode: on})

        await self._async_send(local if reported else None, cloud, expect)

    async def _async_enter_mode(
        self, api: PranaLocalClient, current: PranaState, mode: str
    ) -> None:
        """Start night or boost over the local API, like the Prana app does.

        The firmware leaves an automatic mode on, which then ends night and
        boost within a second.
        """
        for auto in AUTO_MODES:
            if getattr(current, auto):
                await api.set_switch(auto, False)
        await api.set_switch(mode, True)
        if not (current.night or current.boost):
            self._resume_state = current

    async def _async_leave_mode(self, api: PranaLocalClient, current: PranaState) -> None:
        """Leave night or boost over the local API, for what the device did before.

        The firmware ignores turning these modes off. They end when an automatic
        mode is turned on or a speed is set.
        """
        resume = self._resume_state or current
        for auto in AUTO_MODES:
            if getattr(resume, auto) and not getattr(current, auto):
                await api.set_switch(auto, True)
                return
        if current.bound:
            # Boost binds the fans.
            await self._async_resume_fan(api, FAN_BOUNDED, resume.input_speed)
            if resume.bound:
                return
            await api.set_switch("bound", False)
        await self._async_resume_fan(api, FAN_SUPPLY, resume.input_speed)
        await self._async_resume_fan(api, FAN_EXTRACT, resume.output_speed)

    async def _async_resume_fan(self, api: PranaLocalClient, fan: str, speed: int) -> None:
        if speed:
            await api.set_speed(fan, speed)
        else:
            await api.set_fan_on(fan, False)

    async def async_set_brightness(self, brightness: int) -> None:
        """Set the display brightness level."""
        await self._async_send(
            lambda api: api.set_brightness(brightness),
            lambda: self.client.set_brightness(self.device.device_id, brightness),
            lambda expected: replace(expected, brightness=brightness),
        )
