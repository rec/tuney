from pathlib import Path

import pytest

from tuney.app.app import App
from tuney.presets import preset
from tuney.time.char_press import CharPress


def test_bundled_presets_are_listed() -> None:
    assert {'ambient-text', 'midi-controller', 'white-notes'} <= set(
        preset.preset_names()
    )
    assert 'white-notes.scale' not in preset.preset_names()
    assert 'just-14.tuning' not in preset.preset_names()


def test_bundled_preset_loads_partial_config() -> None:
    assert preset.read_preset('white-notes') == {'scale': {'notes': 'ABCDEFG'}}


def test_bundled_section_presets_are_listed_and_loaded() -> None:
    assert 'white-notes' in preset.section_preset_names('scale')
    assert preset.read_section_preset('scale', 'white-notes') == {'notes': 'ABCDEFG'}
    assert 'just-14' in preset.section_preset_names('tuning')
    assert preset.read_section_preset('tuning', 'just-14') == {
        'type': 'computed',
        'computed': {'limit': 14},
    }
    with pytest.raises(ValueError, match='Unknown preset white-notes.scale'):
        preset.read_preset('white-notes.scale')


def test_section_presets_use_double_suffix(monkeypatch, tmp_path) -> None:
    (tmp_path / 'mine.scale.toml').write_text('[scale]\nroot = "D"\n')
    (tmp_path / 'mine.toml').write_text('max_gap = 2.0\n')
    monkeypatch.setattr(preset, 'USER_PRESETS', tmp_path)

    assert preset.section_preset_names('scale') == ['mine', 'white-notes']
    assert preset.read_section_preset('scale', 'mine') == {'root': 'D'}
    assert preset.preset_names() == [
        'mine',
        'ambient-text',
        'midi-controller',
        'white-notes',
    ]


@pytest.mark.parametrize('section', ['scale', 'tuning'])
def test_performance_edits_leave_section_files_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, section: str
) -> None:
    monkeypatch.setattr(preset, 'USER_PRESETS', tmp_path)
    name = f'choir.{section}'
    path = tmp_path / f'{name}.toml'
    path.write_bytes(b'original')
    (tmp_path / f'{name}.json').write_text('{}')
    for candidate in (name, name.upper()):
        with pytest.raises(ValueError, match='reserved'):
            preset.write_preset(candidate, {})
    before = preset.user_preset_snapshot([name])
    assert list(before) == [f'{name}.json']
    preset.delete_presets([name])
    assert path.read_bytes() == b'original'
    preset.restore_user_preset_snapshot(before, preset.user_preset_snapshot([name]))
    assert preset.read_preset(name) == {}
    assert path.read_bytes() == b'original'


def test_preset_rejects_text_data(monkeypatch, tmp_path) -> None:
    path = tmp_path / 'bad.toml'
    path.write_text('text = "not a preset"\n')
    monkeypatch.setattr(preset, 'USER_PRESETS', tmp_path)

    with pytest.raises(ValueError, match='must not contain text'):
        preset.read_preset('bad')


def test_user_presets_can_be_written_deleted_and_restored(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(preset, 'USER_PRESETS', tmp_path)

    preset.write_preset('mine', {'max_gap': 2.0, 'text': 'not a preset'})
    snapshot = preset.user_preset_snapshot(['mine'])
    preset.delete_presets(['mine'])

    assert not (tmp_path / 'mine.toml').exists()

    preset.restore_user_preset_snapshot(snapshot, preset.user_preset_snapshot(['mine']))

    assert preset.read_preset('mine') == {'max_gap': 2.0}


def test_tuney_applies_preset_without_clearing_recorded_text() -> None:
    app = App()
    app.char_presses.append(CharPress('a', time=0))

    app.apply_preset('white-notes')

    assert app.preset == 'white-notes'
    assert app.scale.notes == 'ABCDEFG'
    assert app.char_presses == [CharPress('a', time=0)]


def test_tuney_applies_preset_without_recreating_runtime_objects() -> None:
    app = App(gui=True)
    main_window = object()
    listener = object()
    app.__dict__['main_window'] = main_window
    app.__dict__['keyboard_listener'] = listener

    app.apply_preset('white-notes')

    assert app.main_window is main_window
    assert app.keyboard_listener is listener
