from collections.abc import Callable
from errno import EXDEV
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile
from reccy.runtime.files import atomic_output

from tuney.app.app import App
from tuney.app.audio_recorder import AudioRecorder
from tuney.audio.mixer import NotePress
from tuney.audio.player import Player
from tuney.presets.autosave import Autosave
from tuney.ui.file_commands import on_swap_with_autosave


@pytest.mark.parametrize('existing', [False, True])
@pytest.mark.parametrize('partial', [False, True])
def test_failed_offline_export_preserves_destination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, existing: bool, partial: bool
) -> None:
    destination = tmp_path / 'performance.wav'
    original = b''
    if existing:
        soundfile.write(destination, np.zeros(48_000), 48_000)
        original = destination.read_bytes()

    def fail(
        self: Player,
        output: Path,
        events: list[tuple[int, NotePress]],
        comment: Callable[[], str] | None,
        speech: object,
    ) -> None:
        if partial:
            soundfile.write(output, np.ones(48_000), 48_000)
        raise RuntimeError('export failed')

    monkeypatch.setattr(Player, 'render_file', fail)
    with pytest.raises(RuntimeError, match='export failed'):
        App(output=destination, silent=True, text='a').run_cli()

    assert destination.exists() == existing
    if existing:
        assert destination.read_bytes() == original
    assert list(tmp_path.iterdir()) == ([destination] if existing else [])


@pytest.mark.parametrize('stage', ['start_recording', 'play_cli', 'stop_recording'])
def test_failed_live_export_preserves_destination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stage: str
) -> None:
    destination = tmp_path / 'performance.wav'
    soundfile.write(destination, np.zeros(48_000), 48_000)
    original = destination.read_bytes()
    closed: list[bool] = []

    def fail(*args: object) -> None:
        raise RuntimeError('export failed')

    monkeypatch.setattr(Player, 'start_recording', lambda *a: None)
    monkeypatch.setattr(Player, 'stop_recording', lambda *a: None)
    monkeypatch.setattr(Player, 'stop_all', lambda *a: None)
    monkeypatch.setattr(Player, 'wait', lambda *a: None)
    monkeypatch.setattr(Player, 'close', lambda *a: closed.append(True))
    monkeypatch.setattr(App, 'play_cli', lambda *a: None)
    monkeypatch.setattr(App if stage == 'play_cli' else Player, stage, fail)

    with pytest.raises(RuntimeError, match='export failed'):
        App(output=destination, text='a').run_cli()

    assert destination.read_bytes() == original
    assert list(tmp_path.iterdir()) == [destination]
    assert closed == [True]


def test_atomic_output_replaces_only_after_success(tmp_path: Path) -> None:
    destination = tmp_path / 'output.txt'
    destination.write_text('original')
    with atomic_output(destination) as output:
        output.write_text('replacement')
        assert destination.read_text() == 'original'
    assert destination.read_text() == 'replacement'
    assert list(tmp_path.iterdir()) == [destination]


def test_failed_replace_preserves_destination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    destination = tmp_path / 'output.txt'
    destination.write_text('original')

    def fail(self: Path, target: Path) -> Path:
        raise OSError('replace failed')

    monkeypatch.setattr(Path, 'replace', fail)
    with pytest.raises(OSError, match='replace failed'):
        with atomic_output(destination) as output:
            output.write_text('replacement')
    assert destination.read_text() == 'original'
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize('cross_device', [False, True])
def test_recording_save_only_copies_across_filesystems(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cross_device: bool
) -> None:
    source = tmp_path / 'take.wav'
    soundfile.write(source, np.ones(48_000), 48_000)
    original = source.read_bytes()
    inode = source.stat().st_ino
    destination = tmp_path / 'folder' / 'saved.wav'
    replace = Path.replace

    def move(path: Path, target: Path) -> Path:
        if cross_device and path == source:
            raise OSError(EXDEV, 'different volume')
        return replace(path, target)

    monkeypatch.setattr(Path, 'replace', move)
    recorder = AudioRecorder(path=source)
    recorder.save(destination)
    assert recorder.path is None and not source.exists()
    assert destination.read_bytes() == original
    if not cross_device:
        assert destination.stat().st_ino == inode


def test_failed_recording_save_preserves_recording_and_destination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / 'recording.wav'
    destination = tmp_path / 'saved.wav'
    soundfile.write(source, np.ones(48_000), 48_000)
    soundfile.write(destination, np.zeros(48_000), 48_000)
    original = destination.read_bytes()
    recording = source.read_bytes()
    recorder = AudioRecorder(path=source)

    def different_volume(path: Path, target: Path) -> Path:
        raise OSError(EXDEV, 'different volume')

    monkeypatch.setattr(Path, 'replace', different_volume)

    def fail(source: Path, output: Path) -> None:
        soundfile.write(output, np.ones(48_000), 48_000)
        raise OSError('copy failed')

    monkeypatch.setattr('tuney.app.audio_recorder.copyfile', fail)
    with pytest.raises(OSError, match='copy failed'):
        recorder.save(destination)

    assert destination.read_bytes() == original
    assert source.read_bytes() == recording
    assert recorder.path == source
    assert sorted(tmp_path.iterdir()) == sorted([source, destination])


def test_failed_recording_start_cannot_be_saved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        'tuney.app.audio_recorder.tempfile.gettempdir', lambda: str(tmp_path)
    )

    def fail(self: Player, path: Path, comment: object, append: bool) -> None:
        path.write_bytes(b'partial')
        raise OSError('recording failed')

    monkeypatch.setattr(Player, 'start_recording', fail)
    recorder = AudioRecorder()
    with pytest.raises(OSError, match='recording failed'):
        recorder.start(App(gui=True).player, lambda: lambda: '')

    destination = tmp_path / 'saved.wav'
    recorder.save(destination)
    assert not destination.exists()
    assert recorder.path is None
    assert recorder.comment is None
    assert list(tmp_path.iterdir()) == []


def test_failed_autosave_swap_preserves_previous_autosave(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / 'state.toml'
    App(gui=False, max_gap=2.0).save(path)
    original = path.read_bytes()
    app = App(gui=True, max_gap=3.0)
    app.__dict__['_autosave'] = Autosave(file=path)
    messages: list[str] = []

    def fail(self: App, data: dict[str, object]) -> None:
        assert path.read_bytes() == original
        raise ValueError('restore failed')

    monkeypatch.setattr(App, 'restore_data', fail)
    monkeypatch.setattr(
        'tuney.ui.file_commands.QMessageBox.critical',
        lambda parent, title, message: messages.append(message),
    )
    window = SimpleNamespace(
        app=app,
        history=SimpleNamespace(checkpoint_undo=lambda: None),
    )

    on_swap_with_autosave(window)

    assert messages == ['restore failed']
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]
