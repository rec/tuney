from threading import Thread, get_ident

import mido

from tuney.midi.listener import MidiListener
from tuney.midi.midi import Midi, MidiIn


def test_midi_messages_play_in_order_on_the_consuming_thread() -> None:
    played: list[tuple[int, bool, int]] = []
    midi = Midi(input=MidiIn(channel=2))
    listener = MidiListener(
        midi, lambda note, pressed: played.append((note, pressed, get_ident()))
    )

    def receive() -> None:
        listener.on_message(mido.Message('note_on', note=60, channel=1))
        listener.on_message(mido.Message('note_on', note=60, channel=1, velocity=0))
        listener.on_message(mido.Message('note_on', note=61, channel=0))
        listener.on_message(mido.Message('control_change', channel=1))
        listener.on_message(mido.Message('note_off', note=62, channel=1))

    thread = Thread(target=receive)
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert played == []
    listener.dispatch_pending()
    assert played == [
        (60, True, get_ident()),
        (60, False, get_ident()),
    ]
    listener.dispatch_pending()
    assert len(played) == 2


def test_omni_holds_pitch_until_last_channel_releases() -> None:
    played: list[tuple[int, bool]] = []
    midi = Midi()
    midi.output.note_offset = 12
    listener = MidiListener(midi, lambda note, down: played.append((note, down)))
    for channel in (1, 2):
        listener.on_message(mido.Message('note_on', channel=channel, note=60))
    listener.on_message(mido.Message('note_off', channel=1, note=60))
    listener.dispatch_pending()
    assert played == [(48, True)]
    midi.output.note_offset = 0
    listener.on_message(mido.Message('note_on', channel=2, note=60, velocity=0))
    listener.dispatch_pending()
    assert played == [(48, True), (48, False)]


def test_closing_midi_input_discards_pending_messages() -> None:
    played: list[int] = []
    listener = MidiListener(Midi(), lambda note, pressed: played.append(note))
    listener.on_message(mido.Message('note_on', note=60))
    listener.close()
    listener.dispatch_pending()
    assert played == []


def test_midi_burst_bounds_backlog_and_keeps_release() -> None:
    played: list[tuple[int, bool]] = []
    listener = MidiListener(
        Midi(), lambda note, pressed: played.append((note, pressed))
    )
    for i in range(300):
        listener.on_message(mido.Message('note_on', note=i % 128))
    listener.on_message(mido.Message('note_off', note=60))

    assert len(listener.messages) == 256
    listener.dispatch_pending()
    assert len(played) == 32
    for _ in range(8):
        listener.dispatch_pending()
    assert (60, False) in played
    assert len(played) == 129
