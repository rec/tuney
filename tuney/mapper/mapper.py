from __future__ import annotations

from enum import StrEnum, auto
from functools import cached_property
from math import floor
from string import ascii_lowercase, ascii_uppercase
from typing import Annotated

import tyro
from pydantic import BaseModel, Field
from reccy.configuration.tyro import tyro_option

from ..config.annotations import Beginner, Display, Numeric
from ..config.named_enum import NamedEnum

MIDDLE_NOTE: float = 63.5
DEFAULT_PLAYER_NOTE_OFFSET: int = 44
MAPPER_CENTER: float = MIDDLE_NOTE - DEFAULT_PLAYER_NOTE_OFFSET
DEFAULT_ALPHABET: str = ascii_uppercase + ascii_lowercase


def centered_note_number(index: int, span: int, offset: int) -> int:
    return floor(index - (span - 1) / 2 + MAPPER_CENTER + offset + 0.5)


def linear(m: Mapper) -> dict[str, int]:
    alphabet = m.effective_alphabet
    keys = (
        list(alphabet)
        if m.case_sensitive
        else list(dict.fromkeys(c.lower() for c in alphabet))
    )
    span = m.length or len(keys)

    def note_for_index(index: int) -> int:
        if m.invert:
            index = len(keys) - index - 1
        if m.length:
            index %= m.length
        return centered_note_number(index, span, m.offset)

    return {a: note_for_index(i) for i, a in enumerate(keys)}


class Map(NamedEnum):
    linear = (linear,)

    def __call__(self, m: Mapper) -> dict[str, int]:
        return self.value[0](m)


class Limiter(StrEnum):
    # Notes wrap around from the start when they reach the edge
    wrap = auto()

    # Notes reflect from the edge and start moving in the other direction.
    # The edge note is only played once.
    reflect = auto()

    # Notes reflect from the edge and start moving in the other direction.
    # The edge note is played twice so that all the notes are equally played
    reflect_repeat = auto()

    def __call__(self, note_number: int, range_limit: int, offset: int) -> int:
        if range_limit <= 0:
            return note_number

        low = centered_note_number(0, range_limit, offset)
        high = low + range_limit - 1
        match self:
            case Limiter.wrap:
                return low + (note_number - low) % range_limit

            case Limiter.reflect:
                if range_limit == 1:
                    return low
                period = range_limit * 2 - 2
                wrapped = (note_number - low) % period
                return low + (wrapped if wrapped < range_limit else period - wrapped)

            case Limiter.reflect_repeat:
                period = range_limit * 2
                wrapped = (note_number - low) % period
                return (
                    low + wrapped
                    if wrapped < range_limit
                    else high - wrapped % range_limit
                )


class Mapper(BaseModel):
    map: tyro.conf.Suppress[Map] = Map.linear

    # Characters mapped to note numbers, or the default alphabet if empty
    alphabet: Annotated[
        str | None, tyro_option('-a'), Beginner, Numeric(row=0, width=52)
    ] = None

    # Number of note numbers to cycle through; zero uses the full alphabet
    length: Annotated[int, tyro_option('-l'), Numeric(row=1, min=0, width=3)] = Field(
        0, ge=0
    )

    # Treat uppercase and lowercase characters as distinct
    case_sensitive: Annotated[bool, tyro_option('-C'), Display(column=4, row=1)] = True

    # Reverse the order of mapped note numbers
    invert: Annotated[bool, tyro_option('-I'), Display(column=5, row=1)] = False

    # Offset from the center of the mapped note range
    offset: Annotated[
        int,
        tyro_option('-O', name='mapper-offset'),
        Numeric(column=1, row=1, min=-99, max=99, width=3),
    ] = Field(0, ge=-99, le=99)

    # Limit pitch range to this many notes
    range_limit: Annotated[
        int, tyro_option('-r'), Beginner, Numeric(column=2, row=1, width=3)
    ] = 60

    # What to do when mapped notes are outside the pitch range
    limiter: Annotated[Limiter, tyro_option('-L'), Display(column=3, row=1)] = (
        Limiter.wrap
    )

    @cached_property
    def effective_alphabet(self) -> str:
        return self.alphabet or (
            DEFAULT_ALPHABET if self.case_sensitive else ascii_lowercase
        )

    def __call__(self, k: str) -> int | None:
        return self.char_to_number.get(k if self.case_sensitive else k.lower())

    @cached_property
    def char_to_number(self) -> dict[str, int]:
        return {c: self._limit(n) for c, n in self.map(self).items()}

    def _limit(self, note_number: int) -> int:
        return self.limiter(note_number, self.range_limit, self.offset)
