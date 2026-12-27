"""Broadlink key sweep: one rolling code sent under all 16 key nibbles."""

from __future__ import annotations

import asyncio
import functools
from types import SimpleNamespace

import pytest
from fakes import FakeConfigEntry, make_device
from homeassistant.exceptions import HomeAssistantError
from rf_protocols.codes.somfy.rts import SomfyRTSButton
from rf_protocols.commands.somfy_rts import SomfyRTSCommand

from custom_components.rts_gateway import rf
from custom_components.rts_gateway.const import DOMAIN, SomfyCommand, SomfyProtocol
from custom_components.rts_gateway.cover import SomfyRTSCover
from custom_components.rts_gateway.protocols import build_keyed_command, decode_timings
from custom_components.rts_gateway.rolling_code import RollingCodeStore

TX = "radio_frequency.office"
ADDRESS = 0x123456


def _run(test):
    """Run an async test without a pytest plugin."""

    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        asyncio.run(test(*args, **kwargs))

    return wrapper


def _key(timings):
    """Key byte of the first frame, read straight from the half-bits."""
    start = next(i for i, t in enumerate(timings) if 4000 < t < 6000) + 1
    levels = []
    for t in timings[start:]:
        levels += [t > 0] * min(2, round(abs(t) / 604))
        if len(levels) > 20:
            break
    bits = levels[1:17]
    return int("".join("1" if bits[2 * i + 1] else "0" for i in range(8)), 2)


@pytest.fixture
def sweep(hass, monkeypatch):
    """A Broadlink transmitter that records each burst, on a fast clock."""
    sent = []

    async def send(_hass, transmitter_id, command):
        if sweep_state.fail_at == len(sent):
            raise HomeAssistantError("offline")
        sent.append(command)

    sweep_state = SimpleNamespace(sent=sent, fail_at=None, platform="broadlink", tasks=[])
    monkeypatch.setattr(rf, "rf_async_send_command", send)
    monkeypatch.setattr(rf, "TX_GAP_S", 0.0)
    monkeypatch.setattr(rf, "_air_time_s", lambda _command: 0.002)
    monkeypatch.setattr(
        rf.er,
        "async_get",
        lambda _hass: SimpleNamespace(
            async_get=lambda _id: SimpleNamespace(platform=sweep_state.platform)
        ),
    )

    def background(coro, name):
        task = asyncio.ensure_future(coro)
        sweep_state.tasks.append(task)
        return task

    hass.async_create_background_task = background
    hass.data.setdefault(DOMAIN, {})["rolling_codes"] = RollingCodeStore(hass)
    return sweep_state


def _decode(command):
    return decode_timings(command.get_raw_timings())


@pytest.mark.parametrize("command", [SomfyCommand.UP, SomfyCommand.DOWN, SomfyCommand.MY, SomfyCommand.PROG])
def test_key_7_matches_the_library(command):
    """Only the key may differ from the encoder the motor already accepted."""
    button = {"UP": SomfyRTSButton.UP, "DOWN": SomfyRTSButton.DOWN, "MY": SomfyRTSButton.MY, "PROG": SomfyRTSButton.PROG}
    for code in (1, 17, 300, 65535):
        library = SomfyRTSCommand(
            address=ADDRESS, rolling_code=code, button=button[command.value].value, frame_repeats=3
        )
        keyed = build_keyed_command(ADDRESS, command, code, 7)
        assert keyed.get_raw_timings() == library.get_raw_timings()


@pytest.mark.parametrize("args", [(-1, 1, 0), (1 << 24, 1, 0), (1, 1 << 16, 0), (1, 1, 16)])
def test_out_of_range_values_are_refused(args):
    address, code, key = args
    with pytest.raises(ValueError):
        build_keyed_command(address, SomfyCommand.UP, code, key)


@_run
async def test_one_code_under_every_key(hass, sweep):
    code = await rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.UP)
    assert len(sweep.sent) == 1  # returns once the first burst is on air
    await asyncio.gather(*sweep.tasks)
    assert sorted(_key(c.get_raw_timings()) for c in sweep.sent) == list(range(0xA0, 0xB0))
    assert _key(sweep.sent[0].get_raw_timings()) == 0xA7  # code 1
    frames = [_decode(c) for c in sweep.sent]
    assert {(f.address, f.command, f.rolling_code) for f in frames} == {(ADDRESS, SomfyCommand.UP, code)}
    assert await hass.data[DOMAIN]["rolling_codes"].async_get(ADDRESS) == code + 1


@_run
async def test_new_command_replaces_the_rest_of_a_sweep(hass, sweep):
    await rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.UP)
    await rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.STOP)
    await asyncio.gather(*sweep.tasks)
    commands = [_decode(c).command for c in sweep.sent]
    assert commands.count(SomfyCommand.UP) < 16
    assert commands[-16:] == [SomfyCommand.MY] * 16  # STOP is the MY button


@_run
async def test_other_blind_waits_for_the_whole_sweep(hass, sweep):
    await rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.UP)
    await rf.async_send_command(hass, TX, ADDRESS + 1, SomfyCommand.UP)
    await asyncio.gather(*sweep.tasks)
    assert [_decode(c).address for c in sweep.sent] == [ADDRESS] * 16 + [ADDRESS + 1] * 16


@_run
async def test_pairing_is_never_cut_short(hass, sweep):
    await rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.PROG)
    await rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.DOWN)
    await asyncio.gather(*sweep.tasks)
    assert [_decode(c).command for c in sweep.sent[:16]] == [SomfyCommand.PROG] * 16


@_run
async def test_failures_free_the_transmitter(hass, sweep, caplog):
    sweep.fail_at = 0
    with pytest.raises(HomeAssistantError):
        await rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.UP)
    sweep.fail_at = 3
    await rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.UP)
    await asyncio.gather(*sweep.tasks)
    assert "stopped early" in caplog.text
    sweep.fail_at = None
    await asyncio.wait_for(rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.UP), 2)
    await asyncio.gather(*sweep.tasks)


@_run
async def test_cancel_while_waiting_keeps_the_locks_sane(hass, sweep):
    await rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.PROG)
    waiting = asyncio.ensure_future(rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.UP))
    await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    await asyncio.gather(*sweep.tasks)
    await asyncio.wait_for(rf.async_send_command(hass, TX, ADDRESS, SomfyCommand.UP), 2)
    await asyncio.gather(*sweep.tasks)


def test_only_normal_56_bit_presses_on_a_broadlink_sweep(hass, sweep):
    normal = (SomfyProtocol.RTS_56BIT, 3)
    assert rf._uses_key_sweep(hass, TX, *normal)
    assert not rf._uses_key_sweep(hass, TX, SomfyProtocol.RTS_56BIT, 18)
    assert not rf._uses_key_sweep(hass, TX, SomfyProtocol.RTS_80BIT, 3)
    sweep.platform = "esphome"
    assert not rf._uses_key_sweep(hass, TX, *normal)


def test_both_arrows_stay_usable(hass):
    cover = SomfyRTSCover(hass, FakeConfigEntry(), make_device())
    assert cover.assumed_state is True
