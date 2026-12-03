"""Encoder scales and value text for INTERSECT's self-described parameters.

Controls count in whole encoder steps, so each parameter gets a scale between its
float value and a step index: log for frequencies, a curve for times (fine near
zero), and even steps for the rest.
"""

import math
from dataclasses import dataclass

from pushtoo.modes.intersect.session import ParamInfo

CURVE_STEPS = 240
LINEAR_STEPS = 200


@dataclass(frozen=True)
class Scale:
    minimum: float
    maximum: float
    steps: int
    kind: str = "linear"  # "linear", "log" or "curve"
    coarse: int = 1  # steps per encoder detent; Shift moves one step

    def value(self, index: int) -> float:
        t = max(0, min(self.steps, index)) / self.steps if self.steps else 0.0
        if self.kind == "log":
            return self.minimum * (self.maximum / self.minimum) ** t
        if self.kind == "curve":
            return self.minimum + (self.maximum - self.minimum) * t**3
        return self.minimum + (self.maximum - self.minimum) * t

    def index(self, value: float) -> int:
        span = self.maximum - self.minimum
        if span <= 0 or self.steps <= 0:
            return 0
        value = max(self.minimum, min(self.maximum, value))
        if self.kind == "log":
            t = math.log(value / self.minimum) / math.log(self.maximum / self.minimum)
        elif self.kind == "curve":
            t = ((value - self.minimum) / span) ** (1 / 3)
        else:
            t = (value - self.minimum) / span
        return round(t * self.steps)


def scale_for(info: ParamInfo) -> Scale:
    low, high = info.minimum, info.maximum
    if info.choices:
        return Scale(low, high, max(1, round(high - low)))
    if info.step > 0:
        return Scale(low, high, max(1, round((high - low) / info.step)))
    if info.unit == "Hz" and low > 0:
        return Scale(low, high, CURVE_STEPS, "log", coarse=2)
    if info.unit in ("ms", "Hz"):
        return Scale(low, high, CURVE_STEPS, "curve", coarse=2)
    if info.unit == "bpm":
        return Scale(low, high, round((high - low) * 10), coarse=10)  # Shift: 0.1 BPM
    if info.unit == "dB":
        return Scale(low, high, round((high - low) * 2), coarse=2)  # Shift: 0.5 dB
    if info.unit == "st":
        return Scale(low, high, round((high - low) * 10), coarse=10)  # Shift: 0.1 st
    return Scale(low, high, LINEAR_STEPS, coarse=2)


def value_text(info: ParamInfo, value: float) -> str:
    if info.choices:
        index = round(value - info.minimum)
        return info.choices[index] if 0 <= index < len(info.choices) else "—"
    unit = info.unit
    if unit == "ms":
        if value >= 1000:
            return f"{value / 1000:.2f} s"
        return f"{value:.1f} ms" if value < 10 else f"{value:.0f} ms"
    if unit == "Hz":
        return f"{value / 1000:.2f}k" if value >= 1000 else f"{value:.0f} Hz"
    if unit == "%":
        return f"{value:.0f}%"
    if unit == "dB":
        return "-inf" if value <= info.minimum else f"{value:+.1f} dB"
    if unit == "st":
        return f"{value:+.1f} st" if info.step == 0 else f"{value:+.0f} st"
    if unit == "ct":
        return f"{value:+.0f} ct"
    if unit == "bpm":
        return f"{value:.1f}"
    if info.name == "OUT":
        return str(round(value) + 1)
    return f"{value:g}" if info.step else f"{value:.2f}"
