import json
import tomllib
import warnings

import pytest
import tomlkit
from pydantic.json_schema import PydanticJsonSchemaWarning

from tuney.app.app import App
from tuney.config.serialize import serialize
from tuney.config.tuney import Tuney
from tuney.time.char_press import CharPress
from tuney.time.text_timings import TextTimings


def test_tuney_dump_data_uses_recorded_char_presses():
    app = App()
    app.char_presses.append(CharPress('a', time=0.0))
    app.char_presses.append(CharPress('a', False, 250.0))

    actual = tomllib.loads(tomlkit.dumps(serialize(app.dump_data())))

    assert actual['text'] == [
        {'char': 'a', 'is_press': True, 'time': 0.0},
        {'char': 'a', 'is_press': False, 'time': 250.0},
    ]


def test_snapshot_uses_live_events_instead_of_initial_text() -> None:
    app = App(text=[CharPress('a')])
    app.__dict__['char_presses'] = [CharPress('b', time=125)]
    assert app.dump_data()['text'] == [{'char': 'b', 'is_press': True, 'time': 125}]
    assert App(text=[]).dump_data()['text'] == []
    assert App(text='').dump_data()['text'] == ''


def test_tuney_player_serializes_no_configuration() -> None:
    assert 'player' not in Tuney().model_dump()


def test_tuney_model_json_schema(file_regression) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', PydanticJsonSchemaWarning)
        schema = Tuney.model_json_schema()

    file_regression.check(
        tomlkit.dumps(_toml_schema_value(schema)),
        extension='.toml',
    )


def test_tuney_dump_data_excludes_text_file(tmp_path) -> None:
    path = tmp_path / 'input.txt'
    path.write_text('a')
    app = App(text_file=path, text_timings=TextTimings(overlap=0, timings=[250]))

    actual = tomllib.loads(tomlkit.dumps(serialize(app.dump_data())))

    assert 'text_file' not in actual
    assert actual['text'] == [
        {'char': 'a', 'is_press': True, 'time': 0.0},
        {'char': 'a', 'is_press': False, 'time': 250.0},
    ]


@pytest.mark.parametrize('format_name', ['toml', 'json'])
def test_save(tmp_path, file_regression, format_name) -> None:
    suffix = f'.{format_name}'
    path = tmp_path / f'tuney{suffix}'
    App().save(path)
    text = path.read_text()

    file_regression.check(text, extension=suffix)


def test_save_rejects_unknown_suffix(tmp_path):
    path = tmp_path / 'tuney.txt'

    with pytest.raises(ValueError, match='Do not understand file'):
        App().save(path)


def test_dump_toml_uses_serialized_state() -> None:
    app = App(max_gap=2.0)

    actual = tomllib.loads(app.dump_toml())

    assert actual['max_gap'] == 2.0


@pytest.mark.parametrize(
    'text',
    [
        'max_gap = 2.0\n',
        json.dumps({'max_gap': 2.0}),
    ],
)
def test_restore_text_accepts_toml_and_json(text: str) -> None:
    app = App(max_gap=1.0)
    app.restore_text(text)

    assert app.max_gap == 2.0


def _toml_schema_value(value: object) -> object:
    if value is None:
        return '<null>'
    if isinstance(value, dict):
        return {str(k): _toml_schema_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_toml_schema_value(v) for v in value]
    return value
