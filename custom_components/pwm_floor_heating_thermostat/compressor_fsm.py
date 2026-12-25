"""Danfoss compressor Finite State Machine (FSM) and hardware safety guards."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from .const import (
    FSM_IDLE,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
    FSM_WAITING_MIN_OFF,
    MULTI_ZONE_STARTUP_COOLDOWN_SECONDS,
)

_LOGGER = logging.getLogger(__name__)


def advance_fsm_timers(
    fsm_state: str,
    last_state_change: datetime,
    now: datetime,
    min_cycle_duration: timedelta,
    min_off_duration: timedelta,
) -> tuple[str, datetime]:
    """Advance time-based FSM lock transitions (30-min min run, 15-min min off)."""
    elapsed = (now - last_state_change).total_seconds()
    if fsm_state == FSM_RUNNING_MIN_LOCK and elapsed >= min_cycle_duration.total_seconds():
        return FSM_RUNNING_NORMAL, now
    if fsm_state == FSM_WAITING_MIN_OFF and elapsed >= min_off_duration.total_seconds():
        return FSM_IDLE, now
    return fsm_state, last_state_change


def can_start_compressor(
    fsm_state: str,
    last_state_change: datetime,
    now: datetime,
    min_off_duration: timedelta,
    cycles_today: int,
    max_cycles: int,
) -> tuple[bool, str | None]:
    """Check Danfoss anti-fatigue cycle budget and 15-min pressure equalization lock."""
    if cycles_today >= max_cycles:
        return False, "cycle_budget_exhausted"
    if fsm_state == FSM_WAITING_MIN_OFF:
        elapsed = (now - last_state_change).total_seconds()
        if elapsed < min_off_duration.total_seconds():
            return False, f"min_off_lock ({int(min_off_duration.total_seconds() - elapsed)}s)"
    return True, None


def can_stop_compressor(
    fsm_state: str,
    last_state_change: datetime,
    now: datetime,
    min_cycle_duration: timedelta,
) -> tuple[bool, int]:
    """Check Danfoss 30-min oil-return minimum runtime lock before stopping."""
    if fsm_state == FSM_RUNNING_MIN_LOCK:
        elapsed = (now - last_state_change).total_seconds()
        remaining = int(min_cycle_duration.total_seconds() - elapsed)
        if remaining > 0:
            return False, remaining
    return True, 0


def get_inter_zone_cooldown_remaining(
    shared_state: dict[str, Any] | None,
    zone_id: str,
    now: datetime,
) -> int:
    """Return remaining seconds of the 5-minute inter-compressor anti-inrush cooldown."""
    if shared_state is None:
        return 0
    last_start_ts = shared_state.get("last_start_ts")
    last_start_zone = shared_state.get("last_start_zone")
    if not isinstance(last_start_ts, datetime) or last_start_zone == zone_id:
        return 0
    since_last = (now - last_start_ts).total_seconds()
    if 0 <= since_last < MULTI_ZONE_STARTUP_COOLDOWN_SECONDS:
        return int(MULTI_ZONE_STARTUP_COOLDOWN_SECONDS - since_last)
    return 0


def reconcile_restored_fsm(
    restored_fsm: str,
    heater_state: str | None,
    cycle_start_time: datetime | None,
    last_state_change: datetime | None,
    min_cycle_duration: timedelta,
    now: datetime,
    zone_name: str,
) -> dict[str, Any]:
    """Safely reconcile restored FSM state across restarts while preserving 30-min lock."""
    if restored_fsm in (FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL):
        ref_start = cycle_start_time or last_state_change
        within_min_lock = (
            cycle_start_time is not None and (now - cycle_start_time) < min_cycle_duration
        )
        if heater_state == "on" or (within_min_lock and heater_state != "off"):
            start_ts = ref_start or now
            fsm_state = (
                FSM_RUNNING_MIN_LOCK
                if (now - start_ts) < min_cycle_duration
                else FSM_RUNNING_NORMAL
            )
            _LOGGER.info(
                "Thermostat %s restored active compressor cycle in %s (started at %s) "
                "to preserve Danfoss oil return.",
                zone_name,
                fsm_state,
                start_ts.isoformat(),
            )
            return {
                "fsm_state": fsm_state,
                "cycle_start_time": start_ts,
                "last_state_change": start_ts,
                "heating": True,
                "clear_decision_key": False,
            }

        _LOGGER.warning(
            "Thermostat %s restored after reboot with heater OFF. "
            "Safely transitioned to WAITING_MIN_OFF to enforce Danfoss pressure equalization.",
            zone_name,
        )
        return {
            "fsm_state": FSM_WAITING_MIN_OFF,
            "cycle_start_time": None,
            "last_state_change": now,
            "heating": False,
            "clear_decision_key": True,
        }

    return {
        "fsm_state": restored_fsm,
        "cycle_start_time": cycle_start_time,
        "last_state_change": last_state_change,
        "heating": None,
        "clear_decision_key": False,
    }


def reconcile_external_heater_off(
    elapsed_run_sec: float,
    cycles_today: int,
    hours_run_today: float,
    has_cycle_start: bool,
    now: datetime,
    zone_name: str,
    heater_entity: str,
) -> dict[str, Any]:
    """Reconcile FSM when physical heater rejected turn_on or turned off externally.

    Always enforces FSM_WAITING_MIN_OFF and preserves cycles_today so a compressor
    tripping on a hardware guard (HP/BP switch, thermal overload) or manual override
    can never short-cycle in a loop.
    """
    early_cutoff = elapsed_run_sec < 300.0
    if early_cutoff:
        _LOGGER.warning(
            "Actuator cutoff/rejection for %s: %s is OFF %.0fs after turn_on "
            "(hardware guard or manual override). Enforcing WAITING_MIN_OFF and keeping cycle counted.",
            zone_name,
            heater_entity,
            elapsed_run_sec,
        )
        return {
            "fsm_state": FSM_WAITING_MIN_OFF,
            "cycles_today": cycles_today,
            "hours_run_today": hours_run_today,
            "cycle_start_time": None,
            "last_state_change": now,
            "early_cutoff": True,
        }

    new_hours = hours_run_today + (elapsed_run_sec / 3600.0 if has_cycle_start else 0.0)
    _LOGGER.warning(
        "Heater %s for %s turned OFF externally after %.1f min. "
        "Transitioned FSM to WAITING_MIN_OFF.",
        heater_entity,
        zone_name,
        elapsed_run_sec / 60.0,
    )
    return {
        "fsm_state": FSM_WAITING_MIN_OFF,
        "cycles_today": cycles_today,
        "hours_run_today": new_hours,
        "cycle_start_time": None,
        "last_state_change": now,
        "early_cutoff": False,
    }


def transition_on_start(
    now: datetime,
    last_stop_time: datetime | None,
    effective_dead_time_hours: float,
    cycles_today: int,
    decision_key: str,
) -> dict[str, Any]:
    """Compute centralized FSM state transition upon authorized compressor start."""
    required_rest_sec = 2.0 * effective_dead_time_hours * 3600.0
    started_from_rest = (
        last_stop_time is None or (now - last_stop_time).total_seconds() >= required_rest_sec
    )
    return {
        "fsm_state": FSM_RUNNING_MIN_LOCK,
        "last_state_change": now,
        "cycle_start_time": now,
        "cycle_start_decision_key": decision_key,
        "cycle_started_from_rest": started_from_rest,
        "cycles_today": cycles_today + 1,
    }


def transition_on_stop(
    now: datetime,
    cycle_start_time: datetime | None,
    today_start_utc: datetime,
    hours_run_today: float,
    consecutive_actuator_failures: int,
    decision_key: str,
) -> dict[str, Any]:
    """Compute centralized FSM state transition upon authorized compressor stop."""
    new_hours = hours_run_today
    new_failures = consecutive_actuator_failures
    if cycle_start_time is not None:
        run_sec = (now - cycle_start_time).total_seconds()
        effective_start = max(cycle_start_time, today_start_utc)
        run_sec_today = max(0.0, (now - effective_start).total_seconds())
        new_hours += run_sec_today / 3600.0
        if run_sec >= 300.0:
            new_failures = 0

    return {
        "fsm_state": FSM_WAITING_MIN_OFF,
        "last_state_change": now,
        "last_stop_time": now,
        "last_stop_decision_key": decision_key,
        "cycle_start_time": None,
        "cycle_started_from_rest": False,
        "cycle_start_decision_key": None,
        "hours_run_today": new_hours,
        "consecutive_actuator_failures": new_failures,
    }
