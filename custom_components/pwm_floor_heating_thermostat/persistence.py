"""Single-source persistence (HA Store) and one-time RestoreEntity migration helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.components.climate import (
    PRESET_AWAY,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_NONE,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_COUNTERS_DATE,
    FSM_IDLE,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
    FSM_WAITING_MIN_OFF,
    PRESET_AUTO,
)
from .models import ModelObservation


def parse_iso_history(raw_items: Any, cutoff: datetime) -> list[tuple[datetime, float]]:
    """Parse and prune timestamped float history entries from JSON storage."""
    parsed: list[tuple[datetime, float]] = []
    if not isinstance(raw_items, list):
        return parsed
    for item in raw_items:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        try:
            ts = datetime.fromisoformat(str(item[0]))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            val = float(item[1])
            if ts >= cutoff:
                parsed.append((ts, val))
        except (ValueError, TypeError):
            continue
    return parsed


def build_persisted_state(thermostat: Any) -> dict[str, Any]:
    """Serialize thermostat state, histories, FSM locks, and thermal models to JSON dict."""
    return {
        "hvac_mode": str(thermostat._hvac_mode),
        "target_temp": thermostat._target_temp,
        "preset_mode": thermostat._preset_mode,
        "comfort_temp": thermostat._comfort_temp,
        "fsm_state": thermostat._fsm_state,
        "cycle_start_decision_key": thermostat._cycle_start_decision_key,
        "last_state_change": (
            thermostat._last_state_change.isoformat() if thermostat._last_state_change else None
        ),
        "cycle_start_time": (
            thermostat._cycle_start_time.isoformat() if thermostat._cycle_start_time else None
        ),
        "cycles_today": thermostat._cycles_today,
        "hours_run_today": round(thermostat._hours_run_today, 4),
        "counters_date": str(thermostat._last_day_reset),
        "temp_history": [[t.isoformat(), round(v, 2)] for t, v in thermostat._temp_history[-60:]],
        "cur_temp_ts": thermostat._cur_temp_ts.isoformat() if thermostat._cur_temp_ts else None,
        "outdoor_temp_ts": (
            thermostat._outdoor_temp_ts.isoformat() if thermostat._outdoor_temp_ts else None
        ),
        "last_heat_loss_sample_ts": (
            thermostat._last_heat_loss_sample_ts.isoformat()
            if thermostat._last_heat_loss_sample_ts
            else None
        ),
        "heat_loss_samples_count": thermostat._heat_loss_samples_count,
        "heat_loss_measured_wk": thermostat._heat_loss_measured_wk,
        "cumulative_injected_kwh": round(thermostat._cumulative_injected_kwh, 4),
        "energy_balance_history": [
            [t.isoformat(), round(e, 4), round(ti, 2), round(to, 2)]
            for t, e, ti, to in thermostat._energy_balance_history[-28:]
        ],
        "last_window_open_ts": (
            thermostat._last_window_open_ts.isoformat() if thermostat._last_window_open_ts else None
        ),
        "dead_time_samples_count": thermostat._dead_time_samples_count,
        "dead_time_measured_hours": thermostat._dead_time_measured_hours,
        "last_stop_time": (
            thermostat._last_stop_time.isoformat() if thermostat._last_stop_time else None
        ),
        "last_stop_decision_key": thermostat._last_stop_decision_key,
        "cycle_started_from_rest": thermostat._cycle_started_from_rest,
        "fault_latched": thermostat._fault_latched,
        "consecutive_actuator_failures": thermostat._consecutive_actuator_failures,
        "last_energy_tick_ts": (
            thermostat._last_energy_tick_ts.isoformat() if thermostat._last_energy_tick_ts else None
        ),
        "outdoor_history_24h": [
            [t.isoformat(), round(v, 2)] for t, v in thermostat._outdoor_history_24h[-96:]
        ],
        "weather_forecast_curve": [
            [t.isoformat(), round(v, 2)] for t, v in thermostat._weather_forecast_curve[:24]
        ],
        "weather_forecast_cache_ts": (
            thermostat._weather_forecast_cache_ts.isoformat()
            if thermostat._weather_forecast_cache_ts
            else None
        ),
        "window_open": thermostat._window_open,
        "window_open_time": (
            thermostat._window_open_time.isoformat() if thermostat._window_open_time else None
        ),
        "was_window_open": thermostat._was_window_open,
        "window_recovery_until": (
            thermostat._window_recovery_until.isoformat()
            if thermostat._window_recovery_until
            else None
        ),
        "active_model_state": thermostat._active_model.dump_state(),
        "shadow_models_state": {
            mid: model.dump_state() for mid, model in thermostat._shadow_models.items()
        },
    }


def apply_persisted_store(thermostat: Any, data: dict[str, Any], now: datetime) -> None:
    """Restore thermostat state from the authoritative Home Assistant JSON Store payload."""
    if data.get("hvac_mode") in [HVACMode.HEAT, HVACMode.OFF]:
        thermostat._hvac_mode = HVACMode(data["hvac_mode"])
    if data.get("target_temp") is not None:
        try:
            thermostat._target_temp = float(data["target_temp"])
        except (ValueError, TypeError):
            pass
    stored_preset = data.get("preset_mode")
    if stored_preset == PRESET_AUTO and thermostat._schedule_entity:
        thermostat._preset_mode = PRESET_AUTO
    elif stored_preset in [PRESET_COMFORT, PRESET_ECO, PRESET_AWAY, PRESET_NONE]:
        thermostat._preset_mode = stored_preset
    if data.get("comfort_temp") is not None:
        try:
            thermostat._comfort_temp = float(data["comfort_temp"])
        except (ValueError, TypeError):
            pass

    temp_hist = parse_iso_history(data.get("temp_history"), now - timedelta(minutes=15))
    if temp_hist:
        thermostat._temp_history = temp_hist

    outdoor_hist = parse_iso_history(data.get("outdoor_history_24h"), now - timedelta(hours=24))
    if outdoor_hist:
        thermostat._outdoor_history_24h = outdoor_hist

    weather_curve = parse_iso_history(data.get("weather_forecast_curve"), now - timedelta(hours=1))
    if weather_curve:
        thermostat._weather_forecast_curve = weather_curve

    for attr_name, key, caster in (
        ("_heat_loss_samples_count", "heat_loss_samples_count", int),
        ("_heat_loss_measured_wk", "heat_loss_measured_wk", float),
        ("_dead_time_samples_count", "dead_time_samples_count", int),
        ("_dead_time_measured_hours", "dead_time_measured_hours", float),
        ("_window_open", "window_open", bool),
        ("_was_window_open", "was_window_open", bool),
        ("_consecutive_actuator_failures", "consecutive_actuator_failures", int),
    ):
        val = data.get(key)
        if val is not None:
            try:
                setattr(thermostat, attr_name, caster(val))
            except (ValueError, TypeError):
                pass

    raw_fault = data.get("fault_latched")
    if isinstance(raw_fault, str) and raw_fault:
        thermostat._fault_latched = raw_fault

    for attr_name, key in (
        ("_last_state_change", "last_state_change"),
        ("_cycle_start_time", "cycle_start_time"),
        ("_cur_temp_ts", "cur_temp_ts"),
        ("_outdoor_temp_ts", "outdoor_temp_ts"),
        ("_last_heat_loss_sample_ts", "last_heat_loss_sample_ts"),
        ("_last_energy_tick_ts", "last_energy_tick_ts"),
        ("_weather_forecast_cache_ts", "weather_forecast_cache_ts"),
        ("_window_open_time", "window_open_time"),
        ("_window_recovery_until", "window_recovery_until"),
    ):
        raw_ts = data.get(key)
        if raw_ts is not None:
            try:
                parsed_ts = datetime.fromisoformat(str(raw_ts))
                if parsed_ts.tzinfo is None:
                    parsed_ts = parsed_ts.replace(tzinfo=UTC)
                setattr(thermostat, attr_name, parsed_ts)
            except (ValueError, TypeError):
                pass

    if thermostat._window_recovery_until is not None and now >= thermostat._window_recovery_until:
        thermostat._window_recovery_until = None

    if isinstance(data.get("active_model_state"), dict):
        thermostat._active_model.restore_state(data["active_model_state"])
    elif any(
        k in data
        for k in (
            "filtered_temp",
            "slab_energy_pulses",
            "projection_history",
            "model_error_history",
        )
    ):
        thermostat._active_model.restore_state(data)

    restored_snap = thermostat._active_model.update(
        ModelObservation(
            now_utc=now,
            room_temp=None,
            outdoor_temp=None,
            heater_active=False,
        )
    )
    thermostat._apply_model_snapshot(restored_snap)

    shadow_states = data.get("shadow_models_state")
    if isinstance(shadow_states, dict):
        for mid, smodel in thermostat._shadow_models.items():
            if isinstance(shadow_states.get(mid), dict):
                smodel.restore_state(shadow_states[mid])

    today_str = str(dt_util.now().date())
    if data.get("counters_date") == today_str:
        if data.get("cycles_today") is not None:
            try:
                thermostat._cycles_today = int(data["cycles_today"])
            except (ValueError, TypeError):
                pass
        if data.get("hours_run_today") is not None:
            try:
                thermostat._hours_run_today = float(data["hours_run_today"])
            except (ValueError, TypeError):
                pass

    stored_start_key = data.get("cycle_start_decision_key")
    thermostat._cycle_start_decision_key = (
        stored_start_key if isinstance(stored_start_key, str) else None
    )

    if data.get("cumulative_injected_kwh") is not None:
        try:
            thermostat._cumulative_injected_kwh = max(0.0, float(data["cumulative_injected_kwh"]))
        except (ValueError, TypeError):
            pass

    if isinstance(data.get("energy_balance_history"), list):
        restored_eb: list[tuple[datetime, float, float, float]] = []
        for item in data["energy_balance_history"]:
            if isinstance(item, list) and len(item) == 4:
                ts = dt_util.parse_datetime(str(item[0]))
                if ts is not None:
                    try:
                        restored_eb.append((ts, float(item[1]), float(item[2]), float(item[3])))
                    except (ValueError, TypeError):
                        pass
        thermostat._energy_balance_history = restored_eb[-28:]

    if data.get("last_window_open_ts"):
        parsed_w_ts = dt_util.parse_datetime(str(data["last_window_open_ts"]))
        if parsed_w_ts is not None:
            thermostat._last_window_open_ts = parsed_w_ts
    if data.get("last_stop_time"):
        parsed_stop = dt_util.parse_datetime(str(data["last_stop_time"]))
        if parsed_stop is not None:
            thermostat._last_stop_time = parsed_stop
    stored_stop_key = data.get("last_stop_decision_key")
    thermostat._last_stop_decision_key = (
        stored_stop_key if isinstance(stored_stop_key, str) else None
    )
    if "cycle_started_from_rest" in data:
        thermostat._cycle_started_from_rest = bool(data["cycle_started_from_rest"])

    stored_fsm = data.get("fsm_state")
    if stored_fsm in [FSM_IDLE, FSM_WAITING_MIN_OFF, FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]:
        thermostat._reconcile_restored_fsm(stored_fsm, now)


def migrate_from_restore_entity_state(thermostat: Any, old_state: Any, now: datetime) -> None:
    """One-time fallback migration from RestoreEntity attributes when Store is empty."""
    if old_target := old_state.attributes.get(ATTR_TEMPERATURE):
        try:
            thermostat._target_temp = float(old_target)
        except (ValueError, TypeError):
            pass
    if old_state.state in [HVACMode.HEAT, HVACMode.OFF]:
        thermostat._hvac_mode = HVACMode(old_state.state)

    old_attrs = old_state.attributes
    restored_fsm = old_attrs.get("fsm_state", FSM_IDLE)
    thermostat._reconcile_restored_fsm(restored_fsm, now)

    saved_date = old_attrs.get(ATTR_COUNTERS_DATE)
    today_str = str(dt_util.now().date())
    if saved_date == today_str:
        thermostat._cycles_today = old_attrs.get("compressor_cycles_today", 0)
        thermostat._hours_run_today = old_attrs.get("heating_hours_done_today", 0.0)
    else:
        thermostat._cycles_today = 0
        thermostat._hours_run_today = 0.0

    for attr_name, key, caster in (
        ("_temp_derivative", "temp_derivative_hourly", float),
        ("_temp_projected", "temp_projected_ahead", float),
        ("_heat_loss_measured_wk", "heat_loss_measured_wk", float),
        ("_heat_loss_samples_count", "heat_loss_samples_count", int),
        ("_dead_time_measured_hours", "dead_time_measured_hours", float),
        ("_dead_time_samples_count", "dead_time_samples_count", int),
        ("_model_error", "model_error", float),
        ("_model_error_rms", "model_error_rms", float),
        ("_comfort_temp", "comfort_temp", float),
    ):
        val = old_attrs.get(key)
        if val is not None:
            try:
                setattr(thermostat, attr_name, caster(val))
            except (ValueError, TypeError):
                pass
    if old_attrs.get("temp_derivative_hourly") is not None:
        thermostat._derivative_smooth = thermostat._temp_derivative

    if old_preset := old_attrs.get("preset_mode"):
        if old_preset == PRESET_AUTO and thermostat._schedule_entity:
            thermostat._preset_mode = PRESET_AUTO
        elif old_preset in [PRESET_COMFORT, PRESET_ECO, PRESET_AWAY, PRESET_NONE]:
            thermostat._preset_mode = old_preset
        elif not thermostat._schedule_entity and thermostat._preset_mode == PRESET_AUTO:
            thermostat._preset_mode = PRESET_COMFORT
