from __future__ import annotations

from collections import Counter
from pathlib import Path

import mido

from ..audio.mixer import NotePress
from .midi import ZERO_IS_NOTE_OFF, MidiOut

MIDI_FILE_SUFFIXES = {'.mid', '.midi', '.smf'}
MIDI_FILE_TEMPO = 1_000_000
MIDI_FILE_TICKS_PER_BEAT = 1000


def is_midi_file(path: Path) -> bool:
    return path.suffix.lower() in MIDI_FILE_SUFFIXES


def write_midi_file(
    path: Path, events: list[tuple[int, NotePress]], midi: MidiOut
) -> None:
    file = mido.MidiFile(ticks_per_beat=MIDI_FILE_TICKS_PER_BEAT)
    track = mido.MidiTrack()
    file.tracks.append(track)
    track.append(mido.MetaMessage('set_tempo', tempo=MIDI_FILE_TEMPO, time=0))
    if midi.program is not None:
        track.append(midi.message('program_change', program=midi.program))
    track.append(midi.message('control_change', control=7, value=midi.volume))
    previous = 0
    active: Counter[int] = Counter()
    for frame, note in events:
        tick = max(0, round(frame))
        message = _midi_file_message(midi, note, tick - previous)
        track.append(message)
        if message.type == 'note_on' and message.velocity > 0:
            active[message.note] += 1
        elif active[message.note]:
            active[message.note] -= 1
        previous = tick
    for pitch in active.elements():
        track.append(midi.message('note_on', note=pitch, time=0, velocity=0))
    file.save(str(path))


def _midi_file_message(midi: MidiOut, note: NotePress, time: int) -> mido.Message:
    message_type = 'note_on' if note.is_press or ZERO_IS_NOTE_OFF else 'note_off'
    velocity = max(0, min(127, note.is_press * midi.velocity))
    return midi.message(
        message_type,
        note=midi.midi_note(note.note_number),
        time=time,
        velocity=velocity,
    )
