import mido
from middy import codecs
from middy.tuning import BulkDump, NoChange, Pitch, TuningTable

from ..scale.scale import Scale
from ..scale.tuning import Tuning


def tuning_dump(scale: Scale, tuning: Tuning, note_offset: int = 0) -> mido.Message:
    values: list[Pitch | NoChange] = []
    for note in range(128):
        frequency = scale.frequency(tuning, (note - note_offset) % 128)
        try:
            pitch = Pitch.from_frequency(frequency_hz=frequency).pitch
        except ValueError:
            # Leave keys outside the MIDI tuning range untouched.
            values.append(NoChange())
        else:
            values.append(pitch)
    dump = BulkDump(
        device_id=0x7F, program=0, name='Tuney', table=TuningTable(values=values)
    )
    # Mido supplies the SysEx framing bytes.
    return mido.Message('sysex', data=list(codecs.encode(dump)[1:-1]))
