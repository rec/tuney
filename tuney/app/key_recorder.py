from __future__ import annotations

from collections import deque
from threading import Condition
from typing import TYPE_CHECKING

import mido
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from reccy.configuration.units import Milliseconds, Seconds

from ..audio.speech import (
    PHRASE_PUNCTUATION,
    SpeechPhrase,
    SpeechPlayback,
)
from ..time.char_press import CharPress
from ..time.sequencer import Sequencer
from ..time.units import to_ms
from .input_queue import INPUT_EVENTS_PER_TICK, INPUT_QUEUE_CAPACITY
from .platform_info import instrument, report_error

if TYPE_CHECKING:
    from .app import App


class KeyRecorder(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    _scanned_presses: list[CharPress] | None = PrivateAttr(None)
    _scanned_count: int = PrivateAttr(0)
    _held_notes: dict[str, bool] = PrivateAttr(default_factory=dict)
    _replay_midi: dict[tuple[int, int, int], tuple[mido.OutputPort, int]] = PrivateAttr(
        default_factory=dict
    )

    sequencer: Sequencer | None = Field(default=None, exclude=True)
    speech: SpeechPlayback | None = Field(default=None, exclude=True)
    start_time: Seconds | None = None
    time_offset: Milliseconds = 0.0
    insert_time: Milliseconds | None = None
    backspace_repeat_after_id: str | None = None

    def recorded_char_press(
        self,
        c: CharPress,
        char_presses: list[CharPress],
        max_gap_seconds: Seconds,
    ) -> CharPress:
        if self.start_time is None and c.is_press:
            self.start_time = c.time
            if char_presses and self.insert_time is None:
                self.time_offset = char_presses[-1].time
        start = self.start_time or c.time
        raw_time = to_ms(c.time - start)
        if self.insert_time is not None and c.is_press and c.char != '\b':
            self.time_offset = self.insert_time - raw_time
            self.insert_time = None
        recorded_time = raw_time + self.time_offset
        if (
            (max_gap := to_ms(max_gap_seconds)) > 0
            and c.is_press
            and not self.recorded_notes_on(char_presses)
        ):
            time = char_presses[-1].time if char_presses else 0
            if (gap := recorded_time - time) > max_gap:
                self.time_offset -= gap - max_gap
                recorded_time = raw_time + self.time_offset
        return CharPress(c.char, c.is_press, recorded_time)

    def recorded_notes_on(self, char_presses: list[CharPress]) -> set[str]:
        if (
            char_presses is not self._scanned_presses
            or len(char_presses) < self._scanned_count
        ):
            self.invalidate_held_notes()
            self._scanned_presses = char_presses
        for c in char_presses[self._scanned_count :]:
            if c.is_press:
                self._held_notes[c.char] = True
            else:
                self._held_notes.pop(c.char, None)
        self._scanned_count = len(char_presses)
        return set(self._held_notes)

    def invalidate_held_notes(self) -> None:
        self._scanned_presses = None
        self._scanned_count = 0
        self._held_notes.clear()

    def delete_last_char(self, char_presses: list[CharPress]) -> None:
        instrument('key recorder delete last char', count=len(char_presses))
        index = last_char_index(char_presses)
        if char_presses and char_presses[index].is_press:
            self.insert_time = char_presses[index].time
        del char_presses[index:]
        self.invalidate_held_notes()

    def on_replay(self, state: App) -> None:
        from .text_timing import text_timing_active_indexes

        instrument(
            'key recorder replay start',
            is_replaying=state.main_window.is_replaying,
        )
        sequencer, self.sequencer = self.sequencer, None
        if sequencer:
            instrument('key recorder stop old sequencer')
            sequencer.stop()
        self.release_replay_midi()
        state.player.stop_all()
        self.speech = None

        if state.main_window.is_replaying:
            char_presses = state.replay_char_presses()
            if not char_presses:
                state.stop_replaying()
                return
            instrument('key recorder replay events', count=len(char_presses))
            active_indexes = (
                text_timing_active_indexes(char_presses)
                if state.show_text_timings
                else {}
            )
            if state.show_text_timings:
                state.main_window.update_text_display()
                state.main_window.ui.set_active_text_timing(None)
            else:
                state.main_window.ui.set_text('')
                state.main_window.ui.set_play_cursor(0)

            pending: deque[CharPress | None] = deque()
            changed = Condition()

            def deliver() -> None:
                if (
                    self.sequencer is not sequencer
                    or not state.main_window.is_replaying
                ):
                    return
                with changed:
                    batch = [
                        pending.popleft()
                        for _ in range(min(len(pending), INPUT_EVENTS_PER_TICK))
                    ]
                    more = bool(pending)
                    changed.notify()
                added = []
                for char_press in batch:
                    if char_press is None:
                        break
                    if state.show_text_timings:
                        state.main_window.ui.set_active_text_timing(
                            active_indexes.get(id(char_press)),
                        )
                    elif char_press.is_press:
                        added.append(char_press.char)
                    self.play_replay_char(state, char_press)
                if added:
                    state.main_window.ui.append_text(''.join(added))
                if batch[-1] is None:
                    self.finish_replay(state)
                elif more:
                    state.main_window.after(0, deliver)

            def callback(char_press: CharPress | None) -> None:
                with changed:
                    while (
                        len(pending) >= INPUT_QUEUE_CAPACITY
                        and self.sequencer is sequencer
                    ):
                        changed.wait(0.1)
                    if self.sequencer is not sequencer:
                        return
                    schedule = not pending
                    pending.append(char_press)
                if schedule:
                    state.main_window.after(0, deliver)

            sequencer = self.sequencer = Sequencer(
                char_presses=char_presses,
                callback=callback,
            )

            def start_replay() -> None:
                state.main_window.ui.start_loop_clock()
                instrument('key recorder sequencer start')
                sequencer.start()

            if state.use_speech and char_presses:
                request = state.player.speech_request(
                    speech_phrases(char_presses, state.use_phrase_mode),
                    state.speech_level,
                    state.speech_speed,
                    state.speech_voice,
                )

                def ready(speech: SpeechPlayback | None, error: str | None) -> None:
                    if (
                        self.sequencer is not sequencer
                        or not state.main_window.is_replaying
                    ):
                        return
                    if error is not None:
                        report_error(f'Could not prepare speech: {error}')
                        state.stop_replaying()
                        return
                    if speech is not None:
                        self.speech = speech
                        state.player.play_speech(speech)
                    start_replay()

                def dispatch(speech: SpeechPlayback | None, error: str | None) -> None:
                    state.main_window.after(0, ready, speech, error)

                state.player.prepared_speech.prepare(request, dispatch)
            else:
                start_replay()
        else:
            state.main_window.update_text_display()
            state.main_window.ui.set_play_cursor(None)
            state.main_window.ui.set_active_text_timing(None)
        instrument('key recorder replay end')

    def finish_replay(self, state: App) -> None:
        instrument('key recorder finish replay')
        if not state.main_window.is_replaying:
            return
        self.release_replay_midi()
        if (
            self.speech is not None
            and not self.speech.complete
            and state.player.engine.stream.active
        ):
            sequencer = self.sequencer
            speech = self.speech
            state.player.stop_all(finish_speech=True)

            def finish() -> None:
                if (
                    not state.main_window.is_replaying
                    or self.sequencer is not sequencer
                ):
                    return
                if not speech.complete and state.player.engine.stream.active:
                    if speech.error or state.player.engine.callback_stalled():
                        report_error(
                            speech.error or 'Audio callback stalled during speech'
                        )
                        self.speech = None
                        state.stop_replaying()
                        return
                    state.main_window.after(20, finish)
                else:
                    self.finish_replay(state)

            state.main_window.after(20, finish)
            return
        self.speech = None
        if state.main_window.history.loop_replay:
            state.on_replay()
            return
        state.player.stop_all()
        state.stop_replaying()

    def play_replay_char(self, state: App, press: CharPress) -> None:
        if not (sent := state.play_char(press)):
            return
        port, message = sent
        key = (id(port), message.channel, message.note)
        _, count = self._replay_midi.get(key, (port, 0))
        if message.type == 'note_on' and message.velocity > 0:
            self._replay_midi[key] = port, count + 1
        elif count > 1:
            self._replay_midi[key] = port, count - 1
        else:
            self._replay_midi.pop(key, None)

    def release_replay_midi(self) -> None:
        while self._replay_midi:
            (_, channel, note), (port, count) = self._replay_midi.popitem()
            release = mido.Message('note_on', channel=channel, note=note, velocity=0)
            try:
                for _ in range(count):
                    port.send(release)
            except (OSError, RuntimeError, SystemError, ValueError) as error:
                report_error(f'Could not release replay MIDI note: {error}')

    def clear(self) -> None:
        instrument('key recorder clear')
        self.invalidate_held_notes()
        self.start_time = None
        self.time_offset = 0.0
        self.insert_time = None


def last_char_index(char_presses: list[CharPress]) -> int:
    return next(
        (i for i in range(len(char_presses) - 1, -1, -1) if char_presses[i].is_press), 0
    )


def speech_phrases(
    char_presses: list[CharPress], use_phrase_mode: bool = True
) -> list[SpeechPhrase]:
    if not use_phrase_mode:
        text = ''.join(c.char for c in char_presses if c.is_press).strip()
        start = next(
            (
                c.time / 1000
                for c in char_presses
                if c.is_press and not c.char.isspace()
            ),
            None,
        )
        if text and start is not None:
            return [SpeechPhrase(text=text, start=start)]
        return []

    phrases = []
    phrase = ''
    start = None
    for c in char_presses:
        if not c.is_press:
            continue
        if start is None and not c.char.isspace():
            start = c.time / 1000
        phrase += c.char
        if c.char in PHRASE_PUNCTUATION and start is not None:
            phrases.append(SpeechPhrase(text=phrase.strip(), start=start))
            phrase = ''
            start = None
    if phrase.strip() and start is not None:
        phrases.append(SpeechPhrase(text=phrase.strip(), start=start))
    return phrases
