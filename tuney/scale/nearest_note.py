from math import isfinite

from .table import Table
from .tuning import Tuning

EPSILON = 1e-6


def nearest_note(
    tuning: Tuning, frequency: float, epsilon: float = EPSILON
) -> int | tuple[int, int]:
    if not isfinite(frequency) or frequency <= 0:
        raise ValueError('Expected a positive finite frequency')
    if isinstance(tuning, Tuning) and isinstance(table := tuning.active, Table):
        lower = upper = None
        for note in range(tuning.root_note, tuning.root_note + len(table.values)):
            pitch = tuning(note)
            if abs(pitch - frequency) <= epsilon:
                return note
            if pitch < frequency and (lower is None or pitch > lower[0]):
                lower = pitch, note
            if pitch > frequency and (upper is None or pitch < upper[0]):
                upper = pitch, note
        if lower is None or upper is None:
            raise ValueError('Frequency outside tuning table')
        return lower[1], upper[1]

    start = tuning(0)
    if abs(start - frequency) <= epsilon:
        return 0
    direction = 1 if frequency > start else -1
    index = 64 * direction
    while True:
        pitch = tuning(index)
        if abs(pitch - frequency) <= epsilon:
            return index
        if (pitch - start) * direction <= 0:
            raise ValueError('Expected an increasing tuning')
        if (pitch - frequency) * direction > 0:
            break
        start = pitch
        index *= 2
    below, above = sorted((0, index))
    while (above - below) > 1:
        mid = (below + above) // 2
        f = tuning(mid)
        if abs(f - frequency) <= epsilon:
            return mid
        elif f < frequency:
            below = mid
        else:
            above = mid
    return below, above
