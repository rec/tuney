from io import BytesIO
from multiprocessing.process import BaseProcess
from pathlib import Path
from time import monotonic, sleep

import numpy as np
import pytest
import soundfile

from tuney.app.app import App
from tuney.app.export_job import ExportJob, ExportUpdate
from tuney.time.char_press import CharPress


def test_worker_exports_snapshot_and_reports_progress(
    tmp_path: Path, file_regression
) -> None:
    path = tmp_path / 'export.wav'
    app = App(text=[CharPress('a'), CharPress('a', False, 1100)])
    expected = tmp_path / 'expected.wav'
    app.player.render_file(expected, app.note_events(48_000))
    job = ExportJob(path, app)
    app.sound.master_gain = 0
    app.char_presses.clear()
    progress: list[int] = []
    deadline = monotonic() + 15
    try:
        while not job.poll():
            assert monotonic() < deadline
            progress.append(job.update.percent)
            sleep(0.01)
        assert job.update.error is None
        assert job.update.success
        assert progress
        assert job.update.percent == 100
        data, rate = soundfile.read(path)
        assert rate == 48_000
        assert len(data) >= 48_000
        np.testing.assert_array_equal(data, soundfile.read(expected)[0])
        wav = BytesIO()
        soundfile.write(wav, data, rate, format='WAV', subtype='PCM_16')
        file_regression.check(wav.getvalue(), binary=True, extension='.wav')
    finally:
        job.close()
    assert not job.temporary.exists()
    assert not Path(job.scratch.name).exists()


@pytest.mark.parametrize('existing', [False, True])
def test_cancelled_export_does_not_publish_or_leave_temporary_files(
    tmp_path: Path, existing: bool
) -> None:
    path = tmp_path / 'export.wav'
    if existing:
        path.write_bytes(b'previous recording')
    job = ExportJob(path, App(text=[CharPress('a'), CharPress('a', False, 600_000)]))
    (Path(job.scratch.name) / 'speech.wav').write_bytes(b'unfinished speech')
    deadline = monotonic() + 15
    try:
        while not job.receiver.poll():
            assert monotonic() < deadline
            sleep(0.01)
        job.cancel()
    finally:
        job.close()
    assert job.finished
    assert job.cancelled
    assert not Path(job.scratch.name).exists()
    assert path.exists() is existing
    if existing:
        assert path.read_bytes() == b'previous recording'
    assert list(tmp_path.iterdir()) == ([path] if existing else [])


def test_broken_progress_pipe_cancels_and_cleans_up(tmp_path: Path) -> None:
    path = tmp_path / 'export.wav'
    job = ExportJob(path, App(text='a'))
    job.receiver.close()
    try:
        job.poll()
        assert job.cancelled
        assert 'progress' in str(job.update.error)
    finally:
        job.close()
    assert not job.temporary.exists() and not path.exists()


def test_worker_failure_preserves_destination(tmp_path: Path) -> None:
    path = tmp_path / 'export.unsupported'
    path.write_bytes(b'original')
    job = ExportJob(path, App(text='a'))
    deadline = monotonic() + 15
    try:
        while not job.poll():
            assert monotonic() < deadline
            sleep(0.01)
        assert job.update.error
    finally:
        job.close()
    assert path.read_bytes() == b'original'
    assert list(tmp_path.iterdir()) == [path]


def test_process_start_failure_cleans_temporary_output(
    monkeypatch, tmp_path: Path
) -> None:
    def fail(self: BaseProcess) -> None:
        raise OSError('cannot start worker')

    monkeypatch.setattr(BaseProcess, 'start', fail)
    with pytest.raises(OSError, match='cannot start worker'):
        ExportJob(tmp_path / 'export.wav', App(text='a'))
    assert list(tmp_path.iterdir()) == []


def test_publish_failure_preserves_destination(monkeypatch, tmp_path: Path) -> None:
    path = tmp_path / 'export.wav'
    path.write_bytes(b'original')
    job = ExportJob(path, App(text=[CharPress('a'), CharPress('a', False, 1100)]))

    def fail(self: Path, target: Path) -> Path:
        raise OSError('cannot replace destination')

    monkeypatch.setattr(Path, 'replace', fail)
    deadline = monotonic() + 15
    try:
        while not job.poll():
            assert monotonic() < deadline
            sleep(0.01)
        assert job.update.error == 'cannot replace destination'
    finally:
        job.close()
    assert path.read_bytes() == b'original'
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize('kill_works', [True, False])
def test_close_bounds_stalled_export_worker(
    monkeypatch: pytest.MonkeyPatch, kill_works: bool
) -> None:
    calls: list[object] = []

    class Process:
        alive = True

        def is_alive(self) -> bool:
            return self.alive

        def terminate(self) -> None:
            calls.append('terminate')

        def join(self, timeout: float) -> None:
            calls.append(('join', timeout))

        def kill(self) -> None:
            calls.append('kill')
            if kill_works:
                self.alive = False

    def poll(self: ExportJob) -> bool:
        calls.append('poll')
        self.finished = True
        return True

    job = ExportJob.__new__(ExportJob)
    job.finished = False
    job.cancelled = False
    job.update = ExportUpdate()
    job.process = Process()
    monkeypatch.setattr('tuney.app.export_job.EXPORT_CANCEL_TIMEOUT_SECONDS', 0.01)
    monkeypatch.setattr('tuney.app.export_job.EXPORT_KILL_TIMEOUT_SECONDS', 0.02)
    monkeypatch.setattr(ExportJob, 'poll', poll)

    if kill_works:
        job.close()
        assert job.finished
        assert job.update.error == 'Export worker was killed; export is incomplete'
        assert calls[-1] == 'poll'
    else:
        with pytest.raises(TimeoutError, match='may be incomplete'):
            job.close()
        assert not job.finished
    assert job.cancelled
    assert calls[:4] == ['terminate', ('join', 0.01), 'kill', ('join', 0.02)]


def test_poll_escalates_cancel_without_waiting(monkeypatch) -> None:
    calls = []
    clock = [0.0]

    class Process:
        def is_alive(self) -> bool:
            return True

        def terminate(self) -> None:
            calls.append('terminate')

        def kill(self) -> None:
            calls.append('kill')

    job = ExportJob.__new__(ExportJob)
    job.finished = job.cancelled = False
    job.process = Process()
    monkeypatch.setattr(ExportJob, '_read_updates', lambda _: None)
    monkeypatch.setattr('tuney.app.export_job.monotonic', lambda: clock[0])
    monkeypatch.setattr('tuney.app.export_job.EXPORT_CANCEL_TIMEOUT_SECONDS', 1)
    job.cancel()
    assert not job.poll()
    assert calls == ['terminate']
    clock[0] = 1
    assert not job.poll()
    assert not job.poll()
    assert calls == ['terminate', 'kill']
    clock[0] = 3
    with pytest.raises(TimeoutError, match='did not stop'):
        job.poll()
    assert not job.finished
    assert not job.poll()
    assert calls == ['terminate', 'kill']
