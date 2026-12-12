"""Use pytest -s to compare costs locally without machine-specific time limits."""

import tracemalloc
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from time import process_time

import numpy as np
import pytest
import soundfile

from tuney.app.app import App
from tuney.audio import speech
from tuney.audio.engine import AudioEngine
from tuney.audio.mixer import Mixer
from tuney.audio.voice import Voice
from tuney.time.char_press import CharPress


@contextmanager
def measure(label: str) -> Generator[None]:
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        start = process_time()
        yield
        seconds = process_time() - start
        peak = tracemalloc.get_traced_memory()[1]
        print(f'{label} CPU {seconds:.4f}s, traced peak {peak:,} bytes')
    finally:
        if not tracing:
            tracemalloc.stop()


def test_score_snapshot_preserves_event_timings() -> None:
    app = App(text=[CharPress('a', i % 2 == 0, i * 10) for i in range(10_000)])
    assert app.char_presses is app.text
    with measure('10,000 events'):
        snapshot = app.dump_data()
    assert App.model_validate(snapshot).char_presses == app.char_presses


def test_idle_callback_advances_clock_and_clears_output(tmp_path: Path) -> None:
    engine = AudioEngine(mixer=Mixer(voice_maker=lambda _: Voice()))
    out = np.ones((256, 2), dtype=np.float32)
    with measure('10,000 idle callbacks'):
        for _ in range(10_000):
            engine.callback(out, len(out), None, None)
    assert engine.mixer.frame_count == 2_560_000
    unsigned = np.empty_like(out, dtype=np.uint8)
    engine.callback(unsigned, len(unsigned), None, None)
    assert np.all(unsigned == 128)
    path = tmp_path / 'silence.wav'
    soundfile.write(path, np.tile(out, (188, 1)), 48_000)
    assert not soundfile.read(path)[0].any()


def test_repeated_speech_preserves_overlaps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = []

    def render(
        text: str, rate: int, path: Path, voice: str | None
    ) -> speech._SpeechFile:
        calls.append(text)
        soundfile.write(path, np.full(48_000, 0.25), 48_000)
        return speech._SpeechFile(
            path=path, sample_rate=48_000, frames=48_000, channels=1
        )

    monkeypatch.setattr(speech, '_render_speech', render)
    request = speech.SpeechRequest(
        phrases=[speech.SpeechPhrase(text='hello', start=i / 2) for i in range(32)],
        sample_rate=48_000,
        level=1,
        speed=1,
        voice=None,
    )
    with measure('32 repeated phrases'):
        playback = speech.render_speech(request)
    assert playback is not None
    size = len(playback.segments[0].data._mmap)
    print(f'Speech renders {len(calls)}, scratch {size:,} bytes')
    assert calls == ['hello']
    assert size == 48_000 * 8
    assert playback.total_frames == 16.5 * 48_000
    path = tmp_path / 'speech.wav'
    soundfile.write(path, playback.render(48_000, np.float32, 2), 48_000)
    samples, rate = soundfile.read(path)
    assert rate == 48_000
    np.testing.assert_array_equal(samples[:24_000], 0.25)
    np.testing.assert_array_equal(samples[24_000:], 0.5)
