"""Coordinator for prana_wifi integration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import replace
from datetime import timedelta
import logging

from aiohttp import ClientSession

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import buttons
from .api import (
    PranaDevice,
    PranaWifiAuthError,
    PranaWifiClient,
    PranaWifiConnectionError,
)
from .ble import PranaBleError, PranaBluetooth
from .buttons import PranaRemote
from .const import (
    DEFAULT_MAX_SPEED,
    PRESET_AUTO,
    PRESET_AUTO_PLUS,
    PRESET_BOOST,
    PRESET_BOUND,
    PRESET_HEATING,
    PRESET_NIGHT,
    SOURCE_BLUETOOTH,
    SOURCE_CLOUD,
    SOURCE_LOCAL,
)
from .local import (
    FAN_BOUNDED,
    FAN_EXTRACT,
    FAN_SUPPLY,
    POSITIONS,
    PranaLocalClient,
    PranaLocalError,
    PranaLocalInfo,
)
from .push import PranaCloudPush
from .state import PranaState

_LOGGER = logging.getLogger(__name__)

LOCAL_SCAN_INTERVAL = timedelta(seconds=10)
# Without the local API: how often it is tried again, how often the device is
# polled over Bluetooth, and the cloud while it does not push updates.
SLOW_SCAN_INTERVAL = timedelta(seconds=60)
# Consecutive failed polls before the next connection is used.
LOCAL_MAX_FAILURES = 3
BLUETOOTH_MAX_FAILURES = 3
# Polls for which a Bluetooth connection that failed is left alone.
BLUETOOTH_RETRY_POLLS = 5
# Local polls between Bluetooth reads of what the local API does not report.
FILL_POLLS = 6
# What a device reports about its sensors and its display. One of these that
# is missing from an answer keeps its last value, for this many seconds.
READINGS = (
    "tvoc",
    "co2eq",
    "humidity",
    "atm",
    "inside_t_in",
    "inside_t_out",
    "outside_t",
    "inside_t_2",
    "brightness",
)
READING_HOLD = 300

# Modes that turn each other off.
EXCLUSIVE_MODES = (PRESET_NIGHT, PRESET_BOOST, PRESET_AUTO, PRESET_AUTO_PLUS)
AUTO_MODES = (PRESET_AUTO, PRESET_AUTO_PLUS)
# Local API names of the modes that are called differently there.
LOCAL_SWITCHES = {PRESET_HEATING: "heater"}

CLOUD_ERRORS = (PranaWifiAuthError, PranaWifiConnectionError)

type LocalCommand = Callable[[PranaLocalClient], Awaitable[None]]
type RemoteCommand = Callable[[PranaRemote], Awaitable[None]]


class _CloudRemote:
    """Presses the buttons of a device through the cloud."""

    fresh = False

    def __init__(
        self, client: PranaWifiClient, device_id: str, state: PranaState | None
    ) -> None:
        self._client = client
        self._device_id = device_id
        self._state = state

    async def get_state(self) -> PranaState | None:
        """Return the last known state: the cloud has no newer one."""
        return self._state

    async def press(self, button: int) -> None:
        """Press a button."""
        await self._client.button_clicked(self._device_id, button)


class PranaCoordinator(DataUpdateCoordinator[PranaState]):
    """Keep the state of a Prana device, over the most direct connection.

    The device is polled over its local API. When that fails it is polled over
    Bluetooth, and when that fails too the state comes from the cloud. Commands
    take the same way. The more direct connections are tried again regularly.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        session: ClientSession,
        device: PranaDevice,
        *,
        client: PranaWifiClient | None = None,
        push: PranaCloudPush | None = None,
        bluetooth: PranaBluetooth | None = None,
        host: str | None = None,
        cloud_state: PranaState | None = None,
        store_devices: Callable[[], None] = lambda: None,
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
            update_interval=SLOW_SCAN_INTERVAL,
        )
        self.client = client
        self.device = device
        self.source = (
            SOURCE_LOCAL if host else SOURCE_CLOUD if client else SOURCE_BLUETOOTH
        )
        self.max_speed = device.max_speed or DEFAULT_MAX_SPEED
        self._session = session
        self._push = push
        self._store_devices = store_devices
        self._local = PranaLocalClient(session, host) if host else None
        self._local_failures = 0
        self._local_state: PranaState | None = None
        self._bluetooth = bluetooth
        self._bluetooth_failures = 0
        self._bluetooth_wait = 0
        # What the local API does not report, read over Bluetooth.
        self._fill_state: PranaState | None = None
        self._fill_wait = 0
        self._bluetooth_fills = False
        # The last state without night or boost, to return to from them.
        self._resume_state: PranaState | None = None
        self._cloud_state = cloud_state
        # Whether the cloud state was fetched since the last poll.
        self._cloud_fresh = cloud_state is not None
        # The automatic mode that turning the device off ended, to return to.
        self._mode_before_off: str | None = None
        # Whether the device at the local address told that it is this one.
        self._identified = False
        # Whether an address that is not used was warned about already.
        self._warned = False
        # The last value of every reading, and when it was reported.
        self._readings: dict[str, tuple[float, float]] = {}
        # Held by a command and by a poll: a poll during a command would show
        # the state from before it.
        self._busy = asyncio.Lock()

    @callback
    def async_set_host(self, host: str) -> None:
        """Consider an address that was announced for the device."""
        if self._local is None:
            self._set_local(host)
        elif self._local.host != host:
            self.hass.async_create_background_task(
                self._async_consider_host(host), f"prana_wifi address {self.name}"
            )

    async def _async_consider_host(self, host: str) -> None:
        """Move to an announced address, unless the device answers at the one in use.

        Anything on the network can announce an address for the device.
        """
        current = self._local
        assert current is not None
        try:
            await current.get_state()
            answers = not self._is_other(await current.get_info())
        except PranaLocalError:
            answers = False
        if answers:
            self._refuse(host, f"the device answers at {current.host}")
        elif self._local is current:
            self._set_local(host)

    def _set_local(self, host: str) -> None:
        """Use the local API at an address."""
        self._local = PranaLocalClient(self._session, host)
        self._local_failures = 0
        self._identified = False
        self.hass.async_create_background_task(
            self.async_request_refresh(), f"prana_wifi refresh {self.name}"
        )

    def _refuse(self, host: str, reason: str) -> None:
        """Tell about an address that is not used: once loudly, then quietly."""
        log = _LOGGER.debug if self._warned else _LOGGER.warning
        log("%s: not using the address %s: %s", self.name, host, reason)
        self._warned = True

    def _is_other(self, info: PranaLocalInfo | None) -> bool:
        """Return whether what a device tells about itself is not this device."""
        mac = self.device.mac
        return bool(
            info and info.serial and mac and info.serial.upper() != mac.upper()
        )

    async def async_shutdown(self) -> None:
        """Let go of the cloud and of Bluetooth along with the polling."""
        if self._push is not None:
            self._push.unsubscribe(self.device.device_id)
        if self._bluetooth is not None:
            await self._bluetooth.async_close()
        await super().async_shutdown()

    async def _async_update_data(self) -> PranaState:
        """Fetch the state, once a command that is under way is done."""
        async with self._busy:
            return await self._async_poll()

    async def _async_poll(self) -> PranaState:
        """Fetch the state over the most direct connection that works."""
        if self._local is not None:
            try:
                state = await self._local.get_state()
                if not self._identified:
                    await self._async_identify(self._local)
            except PranaLocalError as err:
                self._local_failures += 1
                if self.source == SOURCE_LOCAL:
                    if (
                        self.data is not None
                        and self._local_failures < LOCAL_MAX_FAILURES
                    ):
                        _LOGGER.debug("%s: local poll failed: %s", self.name, err)
                        return self.data
                    _LOGGER.info("%s: local API unreachable: %s", self.name, err)
            else:
                if self.source != SOURCE_LOCAL or self._local_state is None:
                    _LOGGER.info(
                        "%s: using the local API at %s", self.name, self._local.host
                    )
                self._local_failures = 0
                if self.device.neo and state.boost is None:
                    # A Prana Neo has no boost.
                    state = replace(state, boost=False)
                self._local_state = state
                self._learn(state)
                self._cloud_fresh = False
                # Old firmware does not report every mode. Bluetooth does, and
                # so does the cloud.
                fill = state.night is None or state.boost is None
                if fill:
                    await self._async_fill()
                self._use(SOURCE_LOCAL, cloud=fill and not self._bluetooth_fills)
                return self._remember(self._merge(state))

        if self._bluetooth is not None and self._bluetooth_due():
            try:
                state = await self._bluetooth.get_state()
            except PranaBleError as err:
                self._bluetooth_failures += 1
                if self.source == SOURCE_BLUETOOTH:
                    if (
                        self.data is not None
                        and self._bluetooth_failures < BLUETOOTH_MAX_FAILURES
                    ):
                        _LOGGER.debug("%s: Bluetooth poll failed: %s", self.name, err)
                        return self.data
                    _LOGGER.info("%s: Bluetooth unreachable: %s", self.name, err)
                if self._bluetooth_failures >= BLUETOOTH_MAX_FAILURES:
                    self._bluetooth_wait = BLUETOOTH_RETRY_POLLS
            else:
                if self.source != SOURCE_BLUETOOTH:
                    _LOGGER.info("%s: using Bluetooth", self.name)
                self._bluetooth_failures = 0
                self._use(SOURCE_BLUETOOTH, cloud=False)
                return self._remember(self._settle(state))

        if self.client is None:
            raise UpdateFailed("The device cannot be reached")
        self._use(SOURCE_CLOUD, cloud=True)
        # The cloud is polled only while it does not push its updates.
        if self._cloud_state is None or not (
            self._cloud_fresh or (self._push is not None and self._push.connected)
        ):
            try:
                self._cloud_state = await self.client.get_state(self.device.device_id)
            except CLOUD_ERRORS as err:
                raise UpdateFailed(f"Error communicating with API: {err}") from err
            if self._cloud_state is None:
                raise UpdateFailed("The cloud has no state for the device")
        self._cloud_fresh = False
        return self._remember(self._settle(self._cloud_state))

    async def _async_identify(self, api: PranaLocalClient) -> None:
        """Ask the device that answers at the local address who it is.

        Firmware 49 tells its serial, and whether it is a Prana Neo. Raises
        PranaLocalError when it is another device.
        """
        try:
            info = await api.get_info()
        except PranaLocalError as err:
            # Asked again at the next poll.
            _LOGGER.debug("%s: no device information: %s", self.name, err)
            return
        if self._is_other(info):
            self._refuse(api.host, "another device answers there")
            raise PranaLocalError(f"{api.host} is another device")
        self._identified = True
        # Firmware 47 and 48 have nothing to ask.
        if info is not None and info.neo != self.device.neo:
            self.device.neo = info.neo
            self._store_devices()

    def _learn(self, state: PranaState) -> None:
        """Keep what the local API tells about the device."""
        device = self.device
        told = (
            state.auto_plus is not None,
            state.inside_t_2 is not None,
            state.max_speed or device.max_speed,
        )
        if state.max_speed:
            self.max_speed = state.max_speed
        if not device.local or told != (
            device.auto_plus,
            device.inside_t_2,
            device.max_speed,
        ):
            device.auto_plus, device.inside_t_2, device.max_speed = told
            device.local = True
            self._store_devices()

    def _bluetooth_due(self) -> bool:
        """Return whether Bluetooth is tried now: not on every poll once it failed."""
        if self._bluetooth_failures < BLUETOOTH_MAX_FAILURES:
            return True
        self._bluetooth_wait -= 1
        return self._bluetooth_wait <= 0

    async def _async_fill(self) -> None:
        """Read over Bluetooth, now and then, what the local API does not report."""
        if self._bluetooth is None:
            return
        self._fill_wait -= 1
        if self._fill_wait > 0:
            return
        try:
            self._fill_state = await self._bluetooth.get_state()
        except PranaBleError as err:
            if self._bluetooth_fills:
                _LOGGER.info("%s: Bluetooth unreachable: %s", self.name, err)
            self._bluetooth_fills = False
            self._fill_wait = FILL_POLLS * BLUETOOTH_RETRY_POLLS
        else:
            self._bluetooth_fills = True
            self._fill_wait = FILL_POLLS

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
            else SLOW_SCAN_INTERVAL
        )
        if self._push is None:
            return
        if cloud:
            self._push.subscribe(self.device.device_id, self._handle_push)
        else:
            self._push.unsubscribe(self.device.device_id)

    @callback
    def _handle_push(self, state: PranaState) -> None:
        """Handle a state pushed by the cloud."""
        self._cloud_state = state
        if self.source == SOURCE_CLOUD:
            self._publish(self._settle(state))
        elif self.source == SOURCE_LOCAL and self._local_state is not None:
            self._publish(self._merge(self._local_state))

    def _publish(self, state: PranaState) -> None:
        """Update the entities without rescheduling the next poll."""
        self.data = state
        self.last_update_success = True
        self.async_update_listeners()

    def _remember(self, state: PranaState) -> PranaState:
        """Keep a state without night or boost, to return to from them."""
        if state.night is False and state.boost is False:
            self._resume_state = state
        return state

    def _merge(self, state: PranaState) -> PranaState:
        """Fill in what the local API does not report."""
        fill = self._fill_state if self._bluetooth_fills else self._cloud_state
        if fill is not None and (
            state.night is None or state.boost is None or state.display != fill.display
        ):
            state = replace(
                state,
                night=fill.night if state.night is None else state.night,
                boost=fill.boost if state.boost is None else state.boost,
                display=fill.display,
            )
        return self._settle(state)

    def _settle(self, state: PranaState) -> PranaState:
        """Make a state of the device fit to show.

        The speeds are limited to the highest one the entities offer. A reading
        that is missing for a moment keeps its last value: firmware 49 leaves
        one out of an answer now and then.
        """
        changes: dict[str, float] = {}
        if state.input_speed > self.max_speed:
            changes["input_speed"] = self.max_speed
        if state.output_speed > self.max_speed:
            changes["output_speed"] = self.max_speed
        now = self.hass.loop.time()
        for name in READINGS:
            value = getattr(state, name)
            if value is not None:
                self._readings[name] = (value, now)
            elif (kept := self._readings.get(name)) and now - kept[1] <= READING_HOLD:
                changes[name] = kept[0]
        return replace(state, **changes) if changes else state

    def _remotes(self, state: PranaState | None) -> Iterator[PranaRemote]:
        """Return what can press the buttons of the device, Bluetooth first."""
        if self._bluetooth is not None and (
            self._bluetooth_fills
            or self._bluetooth_failures < BLUETOOTH_MAX_FAILURES
        ):
            yield self._bluetooth
        if self.client is not None:
            yield _CloudRemote(self.client, self.device.device_id, state)

    async def _async_send(
        self,
        local: LocalCommand | None,
        remote: RemoteCommand,
        expect: Callable[[PranaState], PranaState],
    ) -> None:
        """Send a command over the local API, or else with the remote control.

        `expect` returns the state the command leads to; entities show it
        until the device reports its own.
        """
        async with self._busy:
            poll = await self._async_deliver(local, remote, expect)
        if poll:
            await self.async_refresh()

    async def _async_deliver(
        self,
        local: LocalCommand | None,
        remote: RemoteCommand,
        expect: Callable[[PranaState], PranaState],
    ) -> bool:
        """Send a command; returns whether the device is to be polled after it."""
        before = self.data
        if before is not None:
            self._publish(expect(before))
        if local is not None and self._local is not None and self.source == SOURCE_LOCAL:
            try:
                await local(self._local)
            except PranaLocalError as err:
                _LOGGER.debug("%s: local command failed: %s", self.name, err)
            else:
                return True
        error: Exception | None = None
        for control in self._remotes(before):
            try:
                await remote(control)
            except (PranaBleError, *CLOUD_ERRORS) as err:
                _LOGGER.debug("%s: command failed: %s", self.name, err)
                error = err
                continue
            except HomeAssistantError:
                # The command cannot be carried out.
                if before is not None:
                    self._publish(before)
                raise
            # Until these are read again, they tell what the command did.
            if self._cloud_state is not None:
                self._cloud_state = expect(self._cloud_state)
            if self._fill_state is not None:
                self._fill_state = expect(self._fill_state)
            return control.fresh and await self._async_read_back()
        if before is not None:
            self._publish(before)
        raise HomeAssistantError(
            f"{self.name}: command failed: {error or 'the device cannot be reached'}"
        )

    async def _async_read_back(self) -> bool:
        """Read what a command sent over Bluetooth did.

        Returns whether the device is to be polled, to show it.
        """
        assert self._bluetooth is not None
        try:
            state = await self._bluetooth.get_state()
        except PranaBleError:
            # The next poll tells.
            return False
        self._bluetooth_failures = 0
        if self.source == SOURCE_LOCAL:
            self._fill_state = state
            self._bluetooth_fills = True
            self._fill_wait = FILL_POLLS
            return True
        self._publish(self._remember(self._settle(state)))
        return False

    def _fans(self, state: PranaState | None) -> tuple[str, ...]:
        """Return the local API fans that drive both motors."""
        if state is not None and state.bound:
            return (FAN_BOUNDED,)
        return (FAN_SUPPLY, FAN_EXTRACT)

    async def _async_end_position(
        self, api: PranaLocalClient, state: PranaState
    ) -> PranaState:
        """End the Fresh air or the Extract mode of a Prana Neo, to command the motors.

        The mode drives the motors itself, and the device reports what they do
        in it. Returns the state without the mode.
        """
        for kind in POSITIONS:
            if getattr(state, f"{kind}_position"):
                await api.set_position(kind, 0)
                return await api.get_state()
        return state

    async def async_set_power(self, on: bool) -> None:
        """Turn the device on or off."""

        async def local(api: PranaLocalClient) -> None:
            # A fan is only told what it does not do already.
            current = await api.get_state()
            if not on:
                # An automatic mode starts a stopped fan again within a second.
                for auto in AUTO_MODES:
                    if getattr(current, auto):
                        await api.set_switch(auto, False)
                        self._mode_before_off = auto
                current = await self._async_end_position(api, current)
            for fan in self._fans(current):
                running = current.output_on if fan == FAN_EXTRACT else current.input_on
                if running != on:
                    await api.set_fan_on(fan, on)
            if on and self._mode_before_off is not None:
                mode, self._mode_before_off = self._mode_before_off, None
                if not (current.auto or current.auto_plus):
                    await api.set_switch(mode, True)

        async def remote(control: PranaRemote) -> None:
            current = await control.get_state()
            if current is not None and current.on == on:
                return
            if on and not control.fresh:
                # The power button toggles: a state that is not fresh could
                # turn the device off. A speed can only turn it on.
                await control.press(buttons.speed(1))
            else:
                await control.press(buttons.POWER)

        await self._async_send(local, remote, lambda expected: replace(expected, on=on))

    async def async_set_speed(self, speed: int) -> None:
        """Set the speed of both fans; 0 turns the device off."""
        if speed == 0:
            await self.async_set_power(False)
            return
        state = self.data

        async def local(api: PranaLocalClient) -> None:
            current = (
                state if state is None else await self._async_end_position(api, state)
            )
            for fan in self._fans(current):
                if current is None or not (
                    current.output_on if fan == FAN_EXTRACT else current.input_on
                ):
                    await api.set_fan_on(fan, True)
                await api.set_speed(fan, speed)

        await self._async_send(
            local,
            lambda control: control.press(buttons.speed(speed)),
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

        async def local(api: PranaLocalClient) -> None:
            current = (
                state if state is None else await self._async_end_position(api, state)
            )
            target = FAN_BOUNDED if current is not None and current.bound else fan
            if speed == 0:
                await api.set_fan_on(target, False)
                return
            if current is None or not (
                current.input_on if supply else current.output_on
            ):
                await api.set_fan_on(target, True)
            await api.set_speed(target, speed)

        async def remote(control: PranaRemote) -> None:
            current = await control.get_state()
            # A fan whose state is not known is taken to be running.
            running = current is None or (
                current.input_on if supply else current.output_on
            )
            toggle = buttons.INPUT_FAN if supply else buttons.OUTPUT_FAN
            if speed == 0:
                if running:
                    await control.press(toggle)
                return
            if not running and control.fresh:
                await control.press(toggle)
            if current is not None and current.bound:
                # The button of one fan would unbind the fans.
                await control.press(buttons.speed(speed))
            else:
                await control.press(
                    buttons.input_speed(speed) if supply else buttons.output_speed(speed)
                )

        def expect(expected: PranaState) -> PranaState:
            if bound or supply:
                expected = replace(expected, input_on=speed > 0, input_speed=speed)
            if bound or not supply:
                expected = replace(expected, output_on=speed > 0, output_speed=speed)
            return expected

        await self._async_send(local, remote, expect)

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
        # Old firmware does not report every mode locally; those are set with
        # the remote control.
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

        async def remote(control: PranaRemote) -> None:
            current = await control.get_state()
            if current is not None and bool(getattr(current, mode)) == on:
                return
            if on or mode not in (PRESET_NIGHT, PRESET_BOOST):
                await control.press(buttons.MODES[mode])
            else:
                await self._async_press_leave_mode(control, current)

        def expect(expected: PranaState) -> PranaState:
            if on and mode in EXCLUSIVE_MODES:
                return replace(
                    expected, on=True, **{other: other == mode for other in EXCLUSIVE_MODES}
                )
            return replace(expected, **{mode: on})

        await self._async_send(local if reported else None, remote, expect)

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
        for kind in POSITIONS:
            if position := getattr(resume, f"{kind}_position"):
                # A mode of a Prana Neo, which ends night like a speed does.
                await api.set_position(kind, position)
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

    async def _async_press_leave_mode(
        self, control: PranaRemote, current: PranaState | None
    ) -> None:
        """Leave night or boost with the remote control, for what was before.

        Their buttons do not turn these modes off. An automatic mode or a
        speed does.
        """
        if current is not None and (current.auto or current.auto_plus):
            # The device itself reports night at the lowest speed of an
            # automatic mode.
            raise HomeAssistantError(
                f"{self.name}: the automatic mode set this; it ends with that mode"
            )
        resume = self._resume_state
        if resume is None:
            await control.press(buttons.speed(1))
            return
        for auto in AUTO_MODES:
            if getattr(resume, auto):
                await control.press(buttons.MODES[auto])
                return
        await control.press(buttons.speed(resume.input_speed or 1))
        if resume.bound:
            return
        # The speed of one fan unbinds the fans again.
        await control.press(buttons.input_speed(resume.input_speed or 1))
        if resume.output_speed and resume.output_speed != resume.input_speed:
            await control.press(buttons.output_speed(resume.output_speed))

    async def async_set_brightness(self, brightness: int) -> None:
        """Set the display brightness level; 0 turns the display off."""
        await self._async_send(
            lambda api: api.set_brightness(brightness),
            lambda control: control.press(buttons.brightness(brightness)),
            lambda expected: replace(expected, brightness=brightness),
        )

    async def async_set_display(self, item: str) -> None:
        """Set what the display shows, one of DISPLAY_ITEMS."""
        await self._async_send(
            None,  # The local API has no command for it.
            lambda control: control.press(buttons.display(item)),
            lambda expected: replace(expected, display=item),
        )

    async def async_set_position(self, mode: str, position: int) -> None:
        """Set the position of a mode of a Prana Neo, one of POSITIONS; 0 ends it."""

        async def remote(control: PranaRemote) -> None:
            raise HomeAssistantError(
                f"{self.name}: this mode can only be set over the local network"
            )

        def expect(expected: PranaState) -> PranaState:
            changes = {f"{mode}_position": position}
            if position:
                # One mode ends the other.
                changes |= {
                    f"{other}_position": 0 for other in POSITIONS if other != mode
                }
            return replace(expected, **changes)

        await self._async_send(
            lambda api: api.set_position(mode, position), remote, expect
        )
