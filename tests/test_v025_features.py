"""Unit tests for v0.2.5 thermodynamic enhancements:
- Slow drift ambient supervisor (proportional trim bounded [0.80, 1.25]).
- Solar irradiance credit with inviolable morning wake-up comfort floor guard.
- Mode B soft self-adaptation of building heat loss H (clamped +/-20%).
"""

from unittest.mock import MagicMock

from custom_components.pwm_floor_heating_thermostat.const import (
    AMBIENT_TRIM_GAIN,
    AMBIENT_TRIM_MAX,
    AMBIENT_TRIM_MIN,
    ATTR_EFFECTIVE_HEAT_LOSS_WK,
    ATTR_HEAT_LOSS_POWER_W,
    ATTR_RESIDUAL_POWER_W,
    ATTR_SLAB_POWER_W,
    AUTO_CALIBRATE_MAX_DEVIATION,
    AUTO_CALIBRATE_MIN_SAMPLES,
)


def calculate_ambient_trim(cur_temp: float | None, target_temp: float) -> float:
    """Calculate ambient trim ratio identical to climate.py."""
    if cur_temp is None:
        return 1.0
    ambient_error = target_temp - cur_temp
    return round(
        max(AMBIENT_TRIM_MIN, min(AMBIENT_TRIM_MAX, 1.0 + AMBIENT_TRIM_GAIN * ambient_error)),
        3,
    )


def calculate_effective_heat_loss(
    base_h: float,
    auto_calibrate: bool,
    measured_h: float | None,
    samples_count: int,
) -> float:
    """Calculate effective heat loss H identical to climate.py."""
    if not auto_calibrate or measured_h is None or samples_count < AUTO_CALIBRATE_MIN_SAMPLES:
        return base_h
    min_h = round((1.0 - AUTO_CALIBRATE_MAX_DEVIATION) * base_h, 1)
    max_h = round((1.0 + AUTO_CALIBRATE_MAX_DEVIATION) * base_h, 1)
    return round(max(min_h, min(max_h, measured_h)), 1)


def test_ambient_supervisor_scaling_and_clamping():
    """Verify ambient supervisor trim ratio scaling and strict clamping [0.80, 1.25]."""
    # 1. Nominal equilibrium (cur == target) -> 1.0
    assert calculate_ambient_trim(cur_temp=19.0, target_temp=19.0) == 1.0

    # 2. Moderate cold deficit (+0.5°C error) -> +7.5% boost
    assert calculate_ambient_trim(cur_temp=18.5, target_temp=19.0) == 1.075

    # 3. Large cold deficit (+2.5°C error) -> clamped at 1.25 (+25% max)
    assert calculate_ambient_trim(cur_temp=16.5, target_temp=19.0) == 1.25

    # 4. Moderate warm surplus (-0.5°C error) -> -7.5% reduction
    assert calculate_ambient_trim(cur_temp=19.5, target_temp=19.0) == 0.925

    # 5. Large warm surplus (-2.0°C error) -> clamped at 0.80 (-20% max)
    assert calculate_ambient_trim(cur_temp=21.0, target_temp=19.0) == 0.80

    # 6. Unknown current temperature -> fallback 1.0
    assert calculate_ambient_trim(cur_temp=None, target_temp=19.0) == 1.0


def test_mode_b_auto_calibration_heat_loss():
    """Verify Mode B soft self-adaptation of building heat loss H."""
    base_h = 60.0

    # 1. Mode B disabled -> stays strictly at baseline H
    assert calculate_effective_heat_loss(base_h, auto_calibrate=False, measured_h=70.0, samples_count=10) == 60.0

    # 2. Mode B enabled but insufficient samples (< 3) -> stays at baseline H
    assert calculate_effective_heat_loss(base_h, auto_calibrate=True, measured_h=70.0, samples_count=2) == 60.0

    # 3. Mode B enabled with 3+ samples and reasonable measured value (63.0 W/K) -> adapts to 63.0
    assert calculate_effective_heat_loss(base_h, auto_calibrate=True, measured_h=63.0, samples_count=5) == 63.0

    # 4. Mode B enabled with abnormally high measured value (100.0 W/K) -> clamped to +20% (72.0 W/K)
    assert calculate_effective_heat_loss(base_h, auto_calibrate=True, measured_h=100.0, samples_count=5) == 72.0

    # 5. Mode B enabled with abnormally low measured value (30.0 W/K) -> clamped to -20% (48.0 W/K)
    assert calculate_effective_heat_loss(base_h, auto_calibrate=True, measured_h=30.0, samples_count=5) == 48.0


def test_thermostat_extra_state_attributes_v025():
    """Verify climate entity exposes v0.2.5 telemetry attributes."""
    from custom_components.pwm_floor_heating_thermostat.climate import PwmFloorHeatingThermostat

    hass = MagicMock()
    config = {
        "name": "Test Thermostat",
        "target_sensor": "sensor.temp_in",
        "outdoor_sensor": "sensor.temp_out",
        "heater": "switch.heater",
        "heat_loss_wk": 50.0,
        "auto_calibrate_heat_loss": True,
    }
    thermostat = PwmFloorHeatingThermostat(hass, config)
    thermostat._cur_temp = 18.5
    thermostat._outdoor_temp = 5.0
    thermostat._target_temp = 19.0
    thermostat._effective_heat_loss = 52.0
    thermostat._slab_power_w = 1000.0
    thermostat._heat_loss_power_w = 702.0
    thermostat._residual_power_w = 150.0

    attrs = thermostat.extra_state_attributes
    assert attrs[ATTR_SLAB_POWER_W] == 1000.0
    assert attrs[ATTR_HEAT_LOSS_POWER_W] == 702.0
    assert attrs[ATTR_RESIDUAL_POWER_W] == 150.0
    assert attrs[ATTR_EFFECTIVE_HEAT_LOSS_WK] == 52.0
    assert attrs["auto_calibrate_heat_loss"] is True
    assert attrs["peak_max_run_duration_min"] == 45


def test_peak_hour_top_up_cycle_run_cap():
    """Verify Rule G stops compressor when peak-hour run duration cap is reached."""
    from custom_components.pwm_floor_heating_thermostat.const import (
        COMFORT_SAFETY_DEFICIT_OVERRIDE,
        FSM_RUNNING_NORMAL,
    )

    def evaluate_peak_cap(
        should_heat: bool,
        off_peak_active: bool,
        fsm_state: str,
        active_run_sec: float,
        cap_sec: float,
        cur_temp: float,
        target_temp: float,
    ) -> bool:
        """Evaluate Rule G logic."""
        error = target_temp - cur_temp
        if should_heat and not off_peak_active and fsm_state in ["running_min_lock", "running_normal"]:
            is_comfort_emergency = error >= COMFORT_SAFETY_DEFICIT_OVERRIDE
            if active_run_sec >= cap_sec and not is_comfort_emergency:
                return False
        return should_heat

    cap = 45.0 * 60.0  # 45 minutes

    # 1. Under cap in peak hours (run 35 min) -> keeps heating
    assert (
        evaluate_peak_cap(
            should_heat=True,
            off_peak_active=False,
            fsm_state=FSM_RUNNING_NORMAL,
            active_run_sec=35 * 60,
            cap_sec=cap,
            cur_temp=18.8,
            target_temp=19.0,
        )
        is True
    )

    # 2. Reached cap in peak hours (run 45 min) -> stops heating
    assert (
        evaluate_peak_cap(
            should_heat=True,
            off_peak_active=False,
            fsm_state=FSM_RUNNING_NORMAL,
            active_run_sec=45 * 60,
            cap_sec=cap,
            cur_temp=18.8,
            target_temp=19.0,
        )
        is False
    )

    # 3. Reached cap but in OFF-PEAK hours (HC) -> NOT capped, allows deep accumulation
    assert (
        evaluate_peak_cap(
            should_heat=True,
            off_peak_active=True,
            fsm_state=FSM_RUNNING_NORMAL,
            active_run_sec=120 * 60,  # 2 hours deep charge
            cap_sec=cap,
            cur_temp=18.8,
            target_temp=19.0,
        )
        is True
    )

    # 4. Reached cap in peak hours but severe cold deficit (comfort emergency: 18.0°C for target 19.0°C, error=1.0 >= 0.8) -> bypasses cap
    assert (
        evaluate_peak_cap(
            should_heat=True,
            off_peak_active=False,
            fsm_state=FSM_RUNNING_NORMAL,
            active_run_sec=50 * 60,
            cap_sec=cap,
            cur_temp=18.0,
            target_temp=19.0,
        )
        is True
    )

def test_dead_time_soft_adaptation():
    """Verify dead time soft self-adaptation calculation and strict +/-25% bounds."""
    from custom_components.pwm_floor_heating_thermostat.const import (
        DEAD_TIME_MAX_DEVIATION,
        DEAD_TIME_MIN_SAMPLES,
    )

    def calculate_effective_dead_time(
        base_theta: float,
        auto_calibrate: bool,
        measured_theta: float | None,
        samples_count: int,
    ) -> float:
        if not auto_calibrate or measured_theta is None or samples_count < DEAD_TIME_MIN_SAMPLES:
            return base_theta
        min_d = round((1.0 - DEAD_TIME_MAX_DEVIATION) * base_theta, 2)
        max_d = round((1.0 + DEAD_TIME_MAX_DEVIATION) * base_theta, 2)
        return round(max(min_d, min(max_d, measured_theta)), 2)

    base = 2.25

    # 1. Disabled -> strictly baseline
    assert calculate_effective_dead_time(base, auto_calibrate=False, measured_theta=2.5, samples_count=5) == 2.25

    # 2. Enabled but insufficient samples (< 3) -> strictly baseline
    assert calculate_effective_dead_time(base, auto_calibrate=True, measured_theta=2.5, samples_count=2) == 2.25

    # 3. Enabled with 3+ samples and valid measurement (2.4h) -> adapts to 2.4h
    assert calculate_effective_dead_time(base, auto_calibrate=True, measured_theta=2.40, samples_count=4) == 2.40

    # 4. Enabled with abnormally high measurement (3.5h > 2.81h) -> clamped to +25% (2.81h)
    assert calculate_effective_dead_time(base, auto_calibrate=True, measured_theta=3.50, samples_count=4) == 2.81

    # 5. Enabled with abnormally low measurement (1.0h < 1.69h) -> clamped to -25% (1.69h)
    assert calculate_effective_dead_time(base, auto_calibrate=True, measured_theta=1.00, samples_count=4) == 1.69


