"""Tests for Batch 2 fixes: dry-run isolation, HA timezone/DST, midnight accounting, and rc_2node hardening."""

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.const import CONF_NAME
from homeassistant.util import dt as dt_util

from custom_components.pwm_floor_heating_thermostat.climate import (
    PwmFloorHeatingThermostat,
)
from custom_components.pwm_floor_heating_thermostat.const import (
    CONF_DEAD_TIME,
    CONF_DRY_RUN,
    CONF_HEAT_LOSS,
    CONF_HEATER,
    CONF_OBSERVED_HEATER,
    CONF_OFF_PEAK_END_ENTITY,
    CONF_OFF_PEAK_START_ENTITY,
    CONF_OUTDOOR_SENSOR,
    CONF_POWER_WATTS,
    CONF_TARGET_SENSOR,
    CONF_THERMAL_CAPACITY,
    DOMAIN,
    FSM_IDLE,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
)
from custom_components.pwm_floor_heating_thermostat.environment import (
    find_next_schedule_transition,
    parse_schedule_blocks,
    resolve_schedule_temp_at,
)
from custom_components.pwm_floor_heating_thermostat.models.base import ModelObservation
from custom_components.pwm_floor_heating_thermostat.models.rc_2node import Rc2NodeModel


def _make_hass() -> MagicMock:
    hass = MagicMock()
    hass.data = {DOMAIN: {}}
    hass.is_stopping = False
    hass.states.get.return_value = None
    hass.services.async_call = AsyncMock()
    hass.async_create_task = MagicMock(side_effect=lambda coro: coro.close())
    return hass


def test_p1_5_dry_run_energy_pulse_uses_observed_heater():
    """In dry-run with observed_heater, _record_slab_energy_pulse must track observed_heater, not simulated FSM."""
    hass = _make_hass()
    cfg = {
        CONF_NAME: "DryRun Obs",
        CONF_TARGET_SENSOR: "sensor.room",
        CONF_OUTDOOR_SENSOR: "sensor.ext",
        CONF_HEATER: "input_boolean.sim_relay",
        CONF_OBSERVED_HEATER: "switch.real_pac",
        CONF_POWER_WATTS: 6000.0,
        CONF_HEAT_LOSS: 120.0,
        CONF_THERMAL_CAPACITY: 8.0,
        CONF_DEAD_TIME: 2.0,
        CONF_DRY_RUN: True,
    }
    t = PwmFloorHeatingThermostat(hass, cfg)
    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)

    # Case 1: simulated FSM is RUNNING, but observed_heater is OFF -> must NOT accumulate kWh
    t._fsm_state = FSM_RUNNING_NORMAL
    t._cycle_start_time = t0
    t._last_energy_tick_ts = t0
    obs_off = MagicMock(state="off")
    hass.states.get.side_effect = lambda eid: obs_off if eid == "switch.real_pac" else None
    t._record_slab_energy_pulse(t0 + timedelta(hours=1))
    assert t._cumulative_injected_kwh == 0.0

    # Case 2: simulated FSM is IDLE, but observed_heater is ON -> MUST accumulate 6 kWh over 1h
    t._fsm_state = FSM_IDLE
    t._last_energy_tick_ts = t0
    obs_on = MagicMock(state="on")
    hass.states.get.side_effect = lambda eid: obs_on if eid == "switch.real_pac" else None
    t._record_slab_energy_pulse(t0 + timedelta(hours=1))
    assert pytest.approx(t._cumulative_injected_kwh, rel=1e-4) == 6.0


def test_p1_6_dry_run_zone_does_not_stagger_real_zone():
    """Starting a dry-run zone must not write shared last_start_ts or delay a real zone."""
    async def _test():
        hass = _make_hass()
        base = {
            CONF_TARGET_SENSOR: "sensor.room",
            CONF_OUTDOOR_SENSOR: "sensor.ext",
            CONF_POWER_WATTS: 3000.0,
            CONF_HEAT_LOSS: 100.0,
            CONF_THERMAL_CAPACITY: 4.0,
            CONF_DEAD_TIME: 1.0,
        }
        sim_zone = PwmFloorHeatingThermostat(
            hass, {**base, CONF_NAME: "Sim", "unique_id": "sim", CONF_HEATER: "input_boolean.sim", CONF_DRY_RUN: True}
        )
        real_zone = PwmFloorHeatingThermostat(
            hass, {**base, CONF_NAME: "Real", "unique_id": "real", CONF_HEATER: "switch.real", CONF_DRY_RUN: False}
        )
        t0 = datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC)
        for z in (sim_zone, real_zone):
            z._hvac_mode = HVACMode.HEAT
            z._cur_temp = 17.0
            z._target_temp = 20.0
            z._outdoor_temp = 0.0
            z._cur_temp_ts = t0

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await sim_zone._async_control_heating(now=t0)
            assert sim_zone._fsm_state == FSM_RUNNING_MIN_LOCK

        # Shared startup state must NOT have been polluted by sim_zone
        assert hass.data[DOMAIN].get("startup_state", {}).get("last_start_ts") is None

        # Real zone starts 30s later with zero stagger delay
        t1 = t0 + timedelta(seconds=30)
        real_zone._cur_temp_ts = t1
        with patch("homeassistant.util.dt.utcnow", return_value=t1):
            await real_zone._async_control_heating(now=t1)
            assert real_zone._fsm_state == FSM_RUNNING_MIN_LOCK

    asyncio.run(_test())


def test_p1_7_schedule_and_off_peak_respect_ha_local_timezone_and_dst():
    """Schedule resolution, DST transitions, and off-peak slots must use dt_util HA timezone, not OS UTC."""
    paris = ZoneInfo("Europe/Paris")
    prev_tz = dt_util.DEFAULT_TIME_ZONE
    dt_util.set_default_time_zone(paris)
    try:
        blocks = parse_schedule_blocks(
            {
                "sunday": [{"from": "06:00:00", "to": "22:00:00"}],
            }
        )
        # 2026-03-29 is spring-forward DST in Europe/Paris (02:00 CET -> 03:00 CEST, UTC+2)
        # At 00:30 UTC (01:30 CET), next transition to comfort is 06:00 CEST = 04:00 UTC!
        now_utc = datetime(2026, 3, 29, 0, 30, 0, tzinfo=UTC)
        assert resolve_schedule_temp_at(now_utc, blocks, 20.0, 17.5, 16.0) == 17.5

        next_ts, next_temp = find_next_schedule_transition(now_utc, blocks, 20.0, 17.5, 16.0)
        assert next_temp == 20.0
        assert next_ts == datetime(2026, 3, 29, 4, 0, 0, tzinfo=UTC)

        # Off-peak start entity "22:00:00" in Paris winter (UTC+1) at 19:00 UTC (20:00 CET) -> 21:00 UTC
        hass = _make_hass()
        t = PwmFloorHeatingThermostat(
            hass,
            {
                CONF_NAME: "TZ Test",
                CONF_TARGET_SENSOR: "sensor.room",
                CONF_OUTDOOR_SENSOR: "sensor.ext",
                CONF_OFF_PEAK_START_ENTITY: "input_datetime.hc_start",
                CONF_OFF_PEAK_END_ENTITY: "input_datetime.hc_end",
                CONF_DRY_RUN: True,
            },
        )
        st_start = MagicMock(state="22:00:00")
        st_end = MagicMock(state="06:00:00")
        hass.states.get.side_effect = lambda eid: (
            st_start if eid == "input_datetime.hc_start" else st_end if eid == "input_datetime.hc_end" else None
        )
        winter_now = datetime(2026, 12, 15, 19, 0, 0, tzinfo=UTC)  # 20:00 CET
        assert t._find_scheduled_off_peak_start(winter_now) == datetime(2026, 12, 15, 21, 0, 0, tzinfo=UTC)

        winter_hc = datetime(2026, 12, 15, 22, 0, 0, tzinfo=UTC)  # 23:00 CET
        assert t._resolve_off_peak_end(winter_hc) == datetime(2026, 12, 16, 5, 0, 0, tzinfo=UTC)
    finally:
        dt_util.set_default_time_zone(prev_tz)


def test_p1_8_cycle_spanning_midnight_counts_only_post_midnight_hours():
    """A cycle running from 23:30 to 00:30 local must count only 0.5h on the new day."""
    async def _test():
        paris = ZoneInfo("Europe/Paris")
        prev_tz = dt_util.DEFAULT_TIME_ZONE
        dt_util.set_default_time_zone(paris)
        try:
            hass = _make_hass()
            t = PwmFloorHeatingThermostat(
                hass,
                {
                    CONF_NAME: "Midnight Test",
                    CONF_TARGET_SENSOR: "sensor.room",
                    CONF_OUTDOOR_SENSOR: "sensor.ext",
                    CONF_DRY_RUN: True,
                },
            )
            # 2026-12-15 23:30 CET = 22:30 UTC; 2026-12-16 00:30 CET = 23:30 UTC
            t_start = datetime(2026, 12, 15, 22, 30, 0, tzinfo=UTC)
            t_stop = datetime(2026, 12, 15, 23, 30, 0, tzinfo=UTC)

            t._fsm_state = FSM_RUNNING_NORMAL
            t._cycle_start_time = t_start
            t._last_state_change = t_start
            t._hours_run_today = 0.0  # Already reset at local midnight

            with patch("homeassistant.util.dt.utcnow", return_value=t_stop):
                assert pytest.approx(t._total_heating_hours_today, rel=1e-4) == 0.5
                await t._async_stop_heating_safe()
                assert pytest.approx(t._hours_run_today, rel=1e-4) == 0.5
        finally:
            dt_util.set_default_time_zone(prev_tz)

    asyncio.run(_test())


def test_p2_14_pyproject_version_matches_manifest():
    """pyproject.toml version must match manifest.json version."""
    repo_root = Path(__file__).resolve().parents[1]
    manifest = json.loads(
        (repo_root / "custom_components" / "pwm_floor_heating_thermostat" / "manifest.json").read_text()
    )
    pyproject_text = (repo_root / "pyproject.toml").read_text()
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject_text, re.MULTILINE)
    assert match is not None
    assert match.group(1) == manifest["version"]


def test_rc2_hardening_bounded_slab_init_large_dt_and_corrupted_restore():
    """Rc2NodeModel must bound initial t_slab, sub-step medium gaps, reset huge gaps, and survive bad restore data."""
    t0 = datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC)

    # 1. Extreme k_ext / b ratio (0.10 / 0.005 = 20) must clamp initial slab temperature
    m_extreme = Rc2NodeModel(p_chauffe=0.8, a=0.05, b=0.005, k_ext=0.10)
    snap = m_extreme.update(ModelObservation(now_utc=t0, room_temp=20.0, outdoor_temp=0.0, heater_active=False))
    assert snap.slab_temp_est is not None
    assert snap.slab_temp_est <= 35.0  # room + 15°C cap

    # 2. Multi-step integration across a 2-hour gap vs reset across an 8-hour outage
    m = Rc2NodeModel()
    m.update(ModelObservation(now_utc=t0, room_temp=19.0, outdoor_temp=5.0, heater_active=True))
    slab_initial = m._t_slab
    assert slab_initial is not None
    # 2h gap with heater ON -> slab should warm significantly (multi-step, not capped at 15 min)
    m.update(ModelObservation(now_utc=t0 + timedelta(hours=2), room_temp=19.5, outdoor_temp=5.0, heater_active=True))
    assert m._t_slab > slab_initial + 0.8

    # 8h outage (> 6h) -> re-initializes cleanly to room_temp
    m.update(ModelObservation(now_utc=t0 + timedelta(hours=10), room_temp=18.0, outdoor_temp=5.0, heater_active=False))
    assert m._t_room_est == 18.0
    assert m._derivative_smooth == 0.0

    # 3. Corrupted restore_state payload must not raise
    m_bad = Rc2NodeModel()
    m_bad.restore_state(
        {
            "t_slab": "not_a_number",
            "t_room_est": float("nan"),
            "last_update": "invalid-iso",
            "projection_history": [["bad-date", "bad-val"], [t0.isoformat(), 19.5]],
            "model_error_history": "not_a_list",
            "free_gain_w": "oops",
        }
    )
    assert m_bad._t_slab is None
    assert m_bad._t_room_est is None
    assert len(m_bad._projection_history) == 1
    assert m_bad._free_gain_w == 0.0


def test_rc2_edge_cases_zero_params_persistent_none_outdoor_and_extreme_room_temp():
    """Rc2NodeModel must clamp <=0 params, survive persistent outdoor_temp=None, and bound extreme room_temp."""
    import math

    t0 = datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC)

    # 1. Parameters <= 0 must be clamped cleanly to class minimums (no ZeroDivisionError or NaN)
    m_min = Rc2NodeModel(p_chauffe=0.0, a=-1.0, b=0.0, k_ext=0.0, power_watts=0.0, heat_loss_wk=0.0)
    assert m_min._p_chauffe == Rc2NodeModel.MIN_P_CHAUFFE
    assert m_min._a == Rc2NodeModel.MIN_A
    assert m_min._b == Rc2NodeModel.MIN_B
    assert m_min._k_ext == Rc2NodeModel.MIN_K_EXT
    snap_min = m_min.update(ModelObservation(now_utc=t0, room_temp=20.0, outdoor_temp=5.0, heater_active=True))
    assert snap_min.filtered_temp is not None and math.isfinite(snap_min.filtered_temp)

    # 2. Persistent outdoor_temp=None across multiple ticks -> finite state, heat_loss_power_w stays None
    m_no_out = Rc2NodeModel()
    for step in range(6):
        snap = m_no_out.update(
            ModelObservation(
                now_utc=t0 + timedelta(minutes=15 * step),
                room_temp=19.5 - 0.05 * step,
                outdoor_temp=None,
                heater_active=False,
            )
        )
        assert snap.filtered_temp is not None and math.isfinite(snap.filtered_temp)
        assert snap.heat_loss_power_w is None
        assert snap.residual_power_w is None

    # 3. Extreme room_temp spikes (-50°C and +100°C) -> derivative and free_gain stay bounded and finite
    m_ext = Rc2NodeModel()
    m_ext.update(ModelObservation(now_utc=t0, room_temp=20.0, outdoor_temp=5.0, heater_active=False))
    for i, bad_temp in enumerate((-50.0, 100.0), start=1):
        snap = m_ext.update(
            ModelObservation(
                now_utc=t0 + timedelta(minutes=10 * i),
                room_temp=bad_temp,
                outdoor_temp=5.0,
                heater_active=False,
            )
        )
        assert snap.derivative_hourly is not None
        assert -2.5 <= snap.derivative_hourly <= 2.5
        assert snap.free_gain_w is not None
        assert -300.0 <= snap.free_gain_w <= 1500.0


def test_dry_run_observed_heater_tracks_dead_time_inflection():
    """In dry-run with observed_heater, dead-time identification must track observed_heater off->on edges."""
    async def _test():
        hass = _make_hass()
        t0 = datetime(2026, 12, 1, 6, 0, 0, tzinfo=UTC)
        cfg = {
            CONF_NAME: "DryRun DeadTime",
            CONF_TARGET_SENSOR: "sensor.room",
            CONF_OUTDOOR_SENSOR: "sensor.ext",
            CONF_HEATER: "input_boolean.sim_relay",
            CONF_OBSERVED_HEATER: "switch.real_pac",
            CONF_POWER_WATTS: 6000.0,
            CONF_HEAT_LOSS: 120.0,
            CONF_THERMAL_CAPACITY: 8.0,
            CONF_DEAD_TIME: 2.0,
            CONF_DRY_RUN: True,
        }
        t = PwmFloorHeatingThermostat(hass, cfg)
        t._hvac_mode = HVACMode.HEAT
        t._cur_temp = 19.0
        t._target_temp = 19.0
        t._outdoor_temp = 2.0
        t._cur_temp_ts = t0
        t._derivative_smooth = -0.10

        # Real observed heater turns ON at t0 (simulated FSM remains IDLE)
        ev_on = MagicMock()
        ev_on.data = {"new_state": MagicMock(state="on")}
        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            t._async_observed_heater_changed(ev_on)

        assert t._observed_cycle_start_time == t0
        assert t._observed_cycle_started_from_rest is True
        assert t._observed_heating_start_derivative == -0.10

        # 2.0h later, observed heater is still ON and room slope inflects past +0.05°C/h
        t_inflect = t0 + timedelta(hours=2)
        t._cur_temp_ts = t_inflect
        t._derivative_smooth = 0.08
        t._observer_last_update = t_inflect
        obs_on = MagicMock(state="on")
        hass.states.get.side_effect = lambda eid: obs_on if eid == "switch.real_pac" else None

        with patch("homeassistant.util.dt.utcnow", return_value=t_inflect):
            await t._async_control_heating(now=t_inflect)

        assert t._dead_time_samples_count == 1
        assert pytest.approx(t._dead_time_measured_hours, rel=1e-2) == 2.0

    asyncio.run(_test())
