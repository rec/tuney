from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread, get_ident

import numpy as np
import pytest
import soundfile

from tuney.app.audio_recorder import AudioRecorder
from tuney.audio import recording
from tuney.audio.engine import AudioEngine
from tuney.audio.mixer import Mixer, NotePress
from tuney.audio.output_file import AudioFileWriter
from tuney.audio.player import Player
from tuney.audio.recording import Recording
from tuney.audio.voice import Voice


def test_recording_copies_samples_and_stop_waits_for_writer(
    tmp_path: Path, file_regression
) -> None:
    entered, release, stopped = Event(), Event(), Event()
    path = tmp_path / 'recording.wav'

    class Writer(AudioFileWriter):
        def write(self, block: np.ndarray) -> None:
            entered.set()
            assert release.wait(5)
            super().write(block)

    recording = Recording(Writer(path, 48_000, 1))
    block = np.full((48_000, 1), 0.25)
    recording.write(block)
    try:
        assert entered.wait(5)
        block[:] = 0.5

        def stop() -> None:
            recording.close()
            stopped.set()

        thread = Thread(target=stop)
        thread.start()
        assert not stopped.wait(0.05)
    finally:
        release.set()
        recording.close()
    thread.join(5)
    assert stopped.is_set()
    recording.write(block)
    audio, rate = soundfile.read(path)
    assert rate == 48_000
    np.testing.assert_array_equal(audio, np.full(48_000, 0.25))
    file_regression.check(path.read_bytes(), binary=True, extension='.wav')


def test_close_drains_block_accepted_after_reader_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timed_out = Event()
    resume = Event()

    class QueueWithTimeout(Queue[np.ndarray]):
        def get(self, block: bool = True, timeout: float | None = None) -> np.ndarray:
            if not timed_out.is_set():
                timed_out.set()
                assert resume.wait(5)
                raise Empty
            return super().get(block, timeout)

    monkeypatch.setattr(recording, 'Queue', QueueWithTimeout)
    path = tmp_path / 'last.wav'
    take = Recording(AudioFileWriter(path, 48_000, 1), capacity=1)
    assert timed_out.wait(5)
    take.write(np.full((48_000, 1), 0.25))
    closer = Thread(target=take.close)
    closer.start()
    assert take.stopping.wait(5)
    resume.set()
    closer.join(5)
    assert not closer.is_alive()
    audio, rate = soundfile.read(path)
    assert rate == 48_000
    np.testing.assert_array_equal(audio, np.full(48_000, 0.25))


def test_recording_overload_reports_failure_without_blocking(tmp_path: Path) -> None:
    entered, release = Event(), Event()

    class Writer(AudioFileWriter):
        def write(self, block: np.ndarray) -> None:
            entered.set()
            assert release.wait(5)
            super().write(block)

    recording = Recording(Writer(tmp_path / 'overload.wav', 48_000, 1), capacity=1)
    block = np.zeros((48_000, 1))
    recording.write(block)
    try:
        assert entered.wait(5)
        recording.write(block)
        recording.write(block)
    finally:
        release.set()
    with pytest.raises(RuntimeError, match='cannot keep up'):
        recording.close()
    assert recording.writer.file.closed
    assert soundfile.info(tmp_path / 'overload.wav').frames == 96_000
    engine = AudioEngine(mixer=Mixer(voice_maker=lambda _: Voice()), recorder=recording)
    engine.process_notifications()
    assert engine.diagnostics.take_errors() == [
        'Recording failed: Recording stopped: disk writer cannot keep up'
    ]
    engine.process_notifications()
    assert engine.diagnostics.take_errors() == []


def test_recording_write_failure_reaches_caller(tmp_path: Path) -> None:
    class Writer(AudioFileWriter):
        def write(self, block: np.ndarray) -> None:
            raise OSError('disk full')

    recording = Recording(Writer(tmp_path / 'failure.wav', 48_000, 1))
    recording.write(np.zeros((48_000, 1)))
    with pytest.raises(OSError, match='disk full'):
        recording.close()
    assert recording.writer.file.closed


def test_recording_close_times_out_and_writer_keeps_file_until_finished(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    entered, release = Event(), Event()
    path = tmp_path / 'stalled.wav'

    class Writer(AudioFileWriter):
        def write(self, block: np.ndarray) -> None:
            entered.set()
            assert release.wait(5)
            super().write(block)

    monkeypatch.setattr(recording, 'RECORDING_CLOSE_TIMEOUT_SECONDS', 0.01)
    writer = Writer(path, 48_000, 1)
    worker_recording = Recording(writer)
    player = Player()
    player.engine.recorder = worker_recording
    take = AudioRecorder(path=path)
    destination = tmp_path / 'saved.wav'
    worker_recording.write(np.full((48_000, 1), 0.25))
    assert entered.wait(5)

    with pytest.raises(TimeoutError, match='recording may be incomplete'):
        take.stop(player)

    assert worker_recording.worker.is_alive()
    assert worker_recording.worker.daemon
    assert not writer.file.closed
    with pytest.raises(TimeoutError):
        take.save(destination)
    with pytest.raises(TimeoutError):
        take.clear()
    assert not destination.exists()
    release.set()
    monkeypatch.setattr(recording, 'RECORDING_CLOSE_TIMEOUT_SECONDS', 5)
    take.save(destination)
    assert not worker_recording.worker.is_alive()
    assert writer.file.closed
    audio, rate = soundfile.read(destination)
    assert rate == 48_000
    np.testing.assert_array_equal(audio, np.full(48_000, 0.25))


@pytest.mark.parametrize(('rate', 'channels'), [(44_100, 1), (48_000, 2)])
def test_resume_preserves_original_take(
    tmp_path: Path, rate: int, channels: int
) -> None:
    path = tmp_path / 'take.wav'
    soundfile.write(path, np.zeros(48_000), 48_000)
    original = path.read_bytes()
    with pytest.raises(ValueError, match='sample rate or channels'):
        AudioFileWriter(path, rate, channels, append=True)
    assert path.read_bytes() == original


def test_voice_preparation_runs_on_submitting_thread(
    tmp_path: Path, file_regression
) -> None:
    threads: list[int] = []

    def make_voice(note: int) -> Voice:
        threads.append(get_ident())
        return Voice(frequency=440)

    engine = AudioEngine(mixer=Mixer(voice_maker=make_voice))
    engine.submit(NotePress(0))
    block = np.zeros((48_000, 1))
    thread = Thread(target=engine.callback, args=(block, len(block), None, None))
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    assert threads == [get_ident()]
    path = tmp_path / 'voice.wav'
    soundfile.write(path, block, 48_000, subtype='PCM_16')
    expected = Mixer(voice_maker=lambda _: Voice(frequency=440))
    expected.apply(NotePress(0))
    np.testing.assert_allclose(
        soundfile.read(path)[0], expected.render(48_000)[:, 0], atol=1 / 32768
    )
    file_regression.check(path.read_bytes(), binary=True, extension='.wav')
