"""42RLE dipstick target from live transmission fluid temperature.

The Chrysler 9336 / Dorman 917-327 stick is marked every 10 mm. The helper
interpolates the nominal target Logan asked for: about 23 mm at 70°F through
about 76 mm at 200°F. Outside that band the chart is not defined, so the
helper says so instead of inventing a number.
"""

from __future__ import annotations

from typing import Optional

COLD_F = 70.0
HOT_F = 200.0
COLD_MM = 23.0
HOT_MM = 76.0


def temp_f_from_reading(number: Optional[float], system: str) -> Optional[float]:
    """Convert a displayed TFT number back to Fahrenheit."""
    if number is None:
        return None
    if system == "us":
        return float(number)
    return float(number) * 9.0 / 5.0 + 32.0


def target_mm(temp_f: Optional[float]) -> Optional[float]:
    """Nominal dipstick height in mm, or None when the temperature is off the chart."""
    if temp_f is None:
        return None
    value = float(temp_f)
    if value < COLD_F or value > HOT_F:
        return None
    span = HOT_F - COLD_F
    fraction = (value - COLD_F) / span
    return COLD_MM + fraction * (HOT_MM - COLD_MM)


def format_target(temp_f: Optional[float]) -> str:
    """One line for the dashboard helper badge."""
    if temp_f is None:
        return "42RLE dipstick: waiting for transmission fluid temperature."
    millimetres = target_mm(temp_f)
    if millimetres is None:
        if temp_f < COLD_F:
            return (
                f"42RLE dipstick: {temp_f:.0f}°F is below the 70°F chart. "
                "Warm the fluid, idle in Reverse or Drive, then recheck."
            )
        return (
            f"42RLE dipstick: {temp_f:.0f}°F is above the 200°F chart. "
            "Let the fluid cool toward the chart before reading the stick."
        )
    return (
        f"42RLE dipstick target  {millimetres:.0f} mm   "
        f"at {temp_f:.0f}°F   "
        "(Chrysler 9336 / Dorman 917-327, interpolated 23 mm at 70°F to 76 mm at 200°F). "
        "Park level, idle in Reverse or Drive, marks every 10 mm."
    )
