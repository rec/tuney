from __future__ import annotations

import json
import random
import string
import tomllib
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

import tomlkit
from reccy.configuration import units
from reccy.runtime.files import atomic_output
from ufor.accidentals import Accidentals

from ..config.serialize import serialize
from ..config.text_file import read_text_file
from ..presets.preset import is_str_dict, merged_data, read_preset
from ..scale.tuning import Computed, TuningSource
from .app_runtime import AppRuntime
from .platform_info import instrument


class AppState(AppRuntime):
    def pause_capture(self) -> None:
        if (
            window := self.__dict__.get('main_window')
        ) is not None and self.audio_recorder.path is not None:
            window.ui.transport.pause_capture()

    def close_player(self) -> None:
        if (player := self.__dict__.get('player')) is not None:
            self.pause_capture()
            player.close()
            self.__dict__.pop('player')

    def clear(self) -> None:
        instrument('clear')
        main_window = self.__dict__.get('main_window')
        if main_window is None and self.gui:
            main_window = self.main_window
        data = type(self)(gui=self.gui).dump_data()
        if main_window is not None and self.dump_data() != data:
            main_window.history.checkpoint_undo()
        self.restore_data(data)
        self.key_recorder.clear()
        if main_window is not None:
            main_window.ui.rebuild_control_panel()
            main_window.ui.rebuild_note_grid()
            main_window.sync_config_actions()
            main_window.update_text_display()

    def randomize_timing(self) -> None:
        instrument('randomize timing')
        if not (text := self.display_text):
            return
        with self.main_window.history.text_edit() if self.gui else nullcontext():
            self.__dict__['char_presses'] = list(self.text_timings.char_presses(text))
            self.key_recorder.clear()
        if self.gui:
            self.main_window.update_text_display()

    def randomize_settings(self, rng: random.Random | None = None) -> None:
        instrument('randomize settings')
        rng = rng or random.Random()
        if self.gui:
            self.main_window.history.checkpoint_undo()
        intervals, notes = rng.choice(SCALE_CHOICES)
        self.scale = type(self.scale).model_validate(
            units.revalidation_dump(self.scale)
            | {
                'note_names': string.ascii_uppercase,
                'root': rng.choice('ABCDEFG'),
                'begin': 'A',
                'end': 'G',
                'notes': notes,
                'intervals': intervals,
                'accidentals': rng.choice(list(Accidentals)),
                'offset': rng.randint(-12, 12),
            }
        )
        self.tuning = type(self.tuning).model_validate(
            units.revalidation_dump(self.tuning)
            | {
                'type': TuningSource.computed,
                'computed': Computed(
                    limit=rng.choice([0, 0, 0, 3, 5, 7, 11]),
                    notes_per_octave=sum(intervals),
                    octave_ratio=rng.choice([1.5, 2.0, 2.0, 2.0, 3.0]),
                ),
                'detune': rng.uniform(-50, 50),
                'root_frequency': rng.uniform(220, 660),
                'root_note': rng.randint(48, 72),
            }
        )
        self.close_player()
        self.__dict__.pop('note_labels', None)
        if self.gui:
            self.main_window.ui.rebuild_control_panel()
            self.main_window.ui.rebuild_note_grid()
            self.send_midi_tuning_dump()

    def load_text_file(self, path: Path) -> None:
        instrument('load text file', path=path)
        text = read_text_file(path)
        with self.main_window.history.text_edit() if self.gui else nullcontext():
            self.__dict__['char_presses'] = list(self.text_timings.char_presses(text))
            self.key_recorder.clear()
        if self.gui:
            self.main_window.update_text_display()

    def save(self, path: Path) -> None:
        match path.suffix:
            case '.toml':
                text = self.dump_toml()
            case '.json':
                text = json.dumps(serialize(self.dump_data()), indent=2) + '\n'
            case _:
                raise ValueError(f'Do not understand file {path}')
        with atomic_output(path) as output:
            output.write_text(text)

    def save_autosave(self, path: Path) -> None:
        data = serialize(self.dump_data())
        if main_window := self.__dict__.get('main_window'):
            from ..ui.history import WindowState

            geometry = main_window.geometry()
            instrument('autosave window geometry', **main_window.geometry_log_data())
            data['loop'] = units.authored_dump(main_window.history.loop_state)
            data['window'] = WindowState(
                x=geometry.x(),
                y=geometry.y(),
                width=geometry.width(),
                height=geometry.height(),
            ).model_dump()
        text = tomlkit.dumps(data)
        with atomic_output(path) as output:
            output.write_text(text)

    def dump_toml(self) -> str:
        return tomlkit.dumps(serialize(self.dump_data()))

    def restore_text(
        self, text: str, checkpoint: Callable[[], None] | None = None
    ) -> None:
        validated = type(self).model_validate(_read_state_text(text))
        if checkpoint is not None:
            checkpoint()
        self._apply_validated(validated)

    def apply_preset(self, name: str) -> None:
        instrument('apply preset', name=name)
        char_presses = self.__dict__.get('char_presses')
        data = merged_data(
            units.revalidation_dump(self), read_preset(name), {'preset': name}
        )
        self.restore_data(data)
        if char_presses is not None:
            self.__dict__['char_presses'] = char_presses

    def restore_data(self, data: dict[str, object]) -> None:
        instrument('restore data start', keys=sorted(data))
        self._apply_validated(type(self).model_validate(data))
        instrument('restore data end')

    def _apply_validated(self, validated: AppState) -> None:
        listener = self.__dict__.get('midi_listener')
        rebind = listener is not None and self.midi.input != validated.midi.input
        background_changed = self.run_in_background != validated.run_in_background
        if rebind:
            listener.close()
        if self.midi.output == validated.midi.output:
            validated.midi.output = self.midi.output
        else:
            self.key_recorder.release_replay_midi()
            self.midi.output.close()
        self.close_player()
        for field in type(self).model_fields:
            setattr(self, field, getattr(validated, field))
        self.clear_cached_values()
        if listener is not None:
            listener.midi = self.midi
            if rebind:
                listener.start()
                if 'main_window' in self.__dict__:
                    self.main_window.sync_midi_device_monitor()
        if background_changed and 'main_window' in self.__dict__:
            self.sync_background_listener()
        self.send_midi_tuning_dump()

    def sync_background_listener(self) -> None:
        if self.run_in_background:
            self.keyboard_listener.start()
        elif listener := self.__dict__.pop('keyboard_listener', None):
            listener.stop()

    def dump_data(self) -> dict[str, object]:
        # The live sequence can differ from the original text. Dump it only once.
        source = (
            self.model_copy(update={'text': []})
            if isinstance(self.text, list)
            else self
        )
        data = units.authored_dump(source)
        mapper = data.pop('mapper')
        data = {'mapper': mapper, **data}
        if self.char_presses or self.text or self.text_file or self.text_args:
            # Plain timestamps have no authored unit spelling to recover.
            data['text'] = [
                c.model_dump() if type(c.time) is float else units.authored_dump(c)
                for c in self.char_presses
            ]
        return data

    def send_midi_tuning_dump(self) -> None:
        if self.gui and 'main_window' in self.__dict__:
            self.midi.output.send_tuning_dump(self.scale, self.tuning)

    def clear_cached_values(self) -> None:
        keep = {
            'main_window',
            'keyboard_listener',
            'midi_listener',
            'key_recorder',
            'audio_recorder',
        }
        for key in tuple(self.__dict__):
            if key not in keep and key not in type(self).model_fields:
                self.__dict__.pop(key, None)


def _read_state_text(text: str) -> dict[str, object]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as toml_error:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as json_error:
            raise ValueError(
                f'Clipboard does not contain TOML or JSON: {json_error}'
            ) from toml_error
    if not is_str_dict(data):
        raise ValueError('Clipboard does not contain a string dictionary')
    return data


SCALE_CHOICES = [
    ([1] * 12, None),
    ([2, 2, 1, 2, 2, 2, 1], None),
    ([2, 2, 1, 2, 2, 2, 1], 'CDEFGAB'),
    ([2, 2, 3, 2, 3], None),
    ([2, 2, 3, 2, 3], 'CDFGA'),
    ([2, 2, 2, 2, 2, 2], None),
    ([3, 2, 2, 3, 2], None),
]
