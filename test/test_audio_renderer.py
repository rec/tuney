import sys
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import numpy as np
import pytest
import sounddevice
import soundfile
from enge.synth import VoiceRenderer
from pytest_regressions.file_regression import FileRegressionFixture
from sounddevice import CallbackAbort, PortAudioError
from ufor.oscillator import Waveform

from tuney.app.app import App
from tuney.audio import device, speech, test_sheet
from tuney.audio.device import Device
from tuney.audio.engine import (
    COMMANDS_PER_CALLBACK,
    MAX_AUDIO_COMMANDS,
    AudioEngine,
    Configure,
    PlaySpeech,
    StopAll,
)
from tuney.audio.mixer import Mixer, NotePress
from tuney.audio.oscillator import Oscillator
from tuney.audio.output_file import AudioFileWriter
from tuney.audio.player import Player
from tuney.audio.polyphony import Polyphony
from tuney.audio.recording import Recording
from tuney.audio.sound import Binaural, Sound
from tuney.audio.speech import (
    SpeechPhrase,
    SpeechPlayback,
    SpeechRequest,
    SpeechSegment,
)
from tuney.audio.voice import Voice
from tuney.presets import preset
from tuney.scale.scale import Scale
from tuney.time.char_press import CharPress

SAMPLE_RATE = 48_000
SAMPLE_COUNT = SAMPLE_RATE


def _voice_maker(note_number: int) -> Voice:
    return Voice(
        frequency=220 * 2 ** (note_number / 12),
        fade_in=0.1,
        fade_out=0.1,
        oscillator=Oscillator(waveform=Waveform.sine),
        sample_rate=SAMPLE_RATE,
    )


def _mixer(voice_maker: Callable[[int], Voice] = _voice_maker) -> Mixer:
    return Mixer(voice_maker=voice_maker)


def _render_scenario(scenario: str, block_size: int = 997) -> np.ndarray:
    mixer = _mixer()
    blocks: list[np.ndarray] = []
    rendered = 0
    block_index = 0
    while rendered < SAMPLE_COUNT:
        frame_size = min(block_size, SAMPLE_COUNT - rendered)
        notes: list[NotePress] = []
        if block_index == 0:
            notes.append(NotePress(0))
            if scenario in {'overlap', 'stop_all'}:
                notes.append(NotePress(7))
        if scenario == 'envelope' and rendered >= 24_000 > rendered - frame_size:
            notes.append(NotePress(0, False))
        if scenario == 'overlap' and rendered >= 24_000 > rendered - frame_size:
            notes.append(NotePress(0, False))
        if scenario == 'overlap' and rendered >= 36_000 > rendered - frame_size:
            notes.append(NotePress(7, False))
        if scenario == 'stop_all' and rendered >= 24_000 > rendered - frame_size:
            mixer.stop_all()
        for note in notes:
            mixer.apply(note)
        blocks.append(mixer.render(frame_size, np.float32))
        rendered += frame_size
        block_index += 1
    return np.concatenate(blocks)


def _wav(audio: np.ndarray) -> bytes:
    output = BytesIO()
    soundfile.write(output, audio, SAMPLE_RATE, format='WAV', subtype='PCM_16')
    return output.getvalue()


@pytest.mark.parametrize(
    'scenario',
    ['phase_continuity', 'envelope', 'overlap', 'stop_all'],
)
def test_audio_rendering(file_regression, scenario: str) -> None:
    audio = _render_scenario(scenario)

    assert len(audio) == SAMPLE_COUNT
    if scenario == 'phase_continuity':
        np.testing.assert_allclose(
            audio,
            _render_scenario(scenario, 1_024),
            atol=1e-12,
        )
    file_regression.check(_wav(audio), binary=True, extension='.wav')


def test_note_events_reject_repeated_press_and_unmatched_release() -> None:
    mixer = _mixer()
    press = NotePress(0)
    release = NotePress(1, False)

    assert mixer.apply(press)
    assert not mixer.apply(press)
    assert not mixer.apply(release)


@pytest.mark.parametrize('held_frames', [12_000, 30_000])
def test_note_retriggers_during_release(file_regression, held_frames: int) -> None:
    mixer = _mixer()
    assert mixer.apply(NotePress(0))
    first = mixer.render(held_frames)
    assert mixer.apply(NotePress(0, False))
    tail = mixer.render(1_000)
    assert mixer.apply(NotePress(0))
    assert not mixer.apply(NotePress(0))
    attack = mixer.render(12_000)
    np.testing.assert_array_equal(attack, first[:12_000])
    assert mixer.apply(NotePress(0, False))
    remaining = mixer.render(23_000)
    file_regression.check(
        _wav(np.concatenate([first, tail, attack, remaining])),
        binary=True,
        extension='.wav',
    )


def test_callback_records_status_without_printing(
    capsys,
) -> None:
    engine = AudioEngine(mixer=_mixer())

    engine.callback(np.zeros((4, 1)), 4, 0.0, 'underflow')
    engine.process_notifications()

    assert engine.diagnostics.callback_statuses == ['underflow; buffer_size=32']
    assert capsys.readouterr().out == ''


def test_underflow_increases_buffer_size() -> None:
    buffer_sizes = [32]

    def increase_buffer_size() -> int:
        buffer_sizes[0] += 32
        return buffer_sizes[0]

    engine = AudioEngine(
        mixer=_mixer(),
        buffer_size=buffer_sizes[0],
        increase_buffer_size=increase_buffer_size,
    )

    engine.callback(np.zeros((4, 1)), 4, 0.0, 'output underflow')
    assert engine.buffer_size == 32
    engine.process_notifications()

    assert engine.buffer_size == 64
    assert engine.diagnostics.callback_statuses == ['output underflow; buffer_size=64']


def test_underflow_logs_buffer_size(caplog) -> None:
    caplog.set_level('INFO', logger='tuney.app.platform_info')
    engine = AudioEngine(
        mixer=_mixer(),
        buffer_size=32,
        increase_buffer_size=lambda: 64,
    )

    engine.callback(np.zeros((4, 1)), 4, 0.0, 'output underflow')
    engine.process_notifications()

    assert any(
        'output underflow; buffer_size=64' in message for message in caplog.messages
    )


def test_underflow_resizes_stream_without_resetting_notes(
    monkeypatch, file_regression
) -> None:
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    increases: list[int] = []

    def increase() -> int:
        increases.append(64)
        return 64

    engine = AudioEngine(mixer=_mixer(), increase_buffer_size=increase)
    engine.submit(NotePress(0))
    engine.start()
    original = engine.stream
    first = np.zeros((24_000, 1))
    engine.callback(first, len(first), None, 'output underflow')
    second = np.zeros((24_000, 1))
    engine.callback(second, len(second), None, 'output underflow')
    assert engine.stream is original
    assert increases == []
    engine.process_notifications()
    assert not original.active
    assert original.closed
    assert engine.stream is not original
    assert engine.stream.blocksize == 64
    assert engine.stream.active
    assert increases == [64]
    assert engine.diagnostics.callback_statuses[0] == (
        'output underflow; buffer_size=64; active_blocksize=32'
    )
    last = np.zeros((48_000, 1))
    engine.callback(last, len(last), None, None)
    engine.close()
    audio = np.concatenate([first, second, last])
    expected = _mixer()
    expected.apply(NotePress(0))
    np.testing.assert_allclose(audio, expected.render(len(audio)), atol=1e-11)
    file_regression.check(_wav(audio), binary=True, extension='.wav')


def test_failed_buffer_resize_reports_device_error(monkeypatch) -> None:
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    engine = AudioEngine(mixer=_mixer(), increase_buffer_size=lambda: 64)
    engine.start()

    def fail(**kwargs: object) -> None:
        raise PortAudioError('cannot reopen device')

    monkeypatch.setattr(sounddevice, 'OutputStream', fail)
    engine.notifications.put((False, 'output underflow'))
    engine.process_notifications()
    assert engine.diagnostics.take_errors() == ['cannot reopen device']
    assert engine.playback_complete.is_set()
    assert 'stream' not in engine.__dict__


def test_engine_master_gain_scales_output() -> None:
    engine = AudioEngine(mixer=_mixer(), master_gain=0.25)
    engine.submit(NotePress(0))
    out = np.zeros((128, 1), dtype=np.float32)

    engine.callback(out, len(out), 0.0, None)

    expected = AudioEngine(mixer=_mixer())
    expected.submit(NotePress(0))
    unscaled = np.zeros((128, 1), dtype=np.float32)
    expected.callback(unscaled, len(unscaled), 0.0, None)
    np.testing.assert_allclose(out, unscaled * 0.25)


@pytest.mark.parametrize('dtype', ['int8', 'uint8', 'int16', 'int32'])
def test_integer_output_scales_and_clips_without_changing_recording(
    tmp_path: Path, dtype: str
) -> None:
    path = tmp_path / 'recorded.wav'
    engine = AudioEngine(mixer=_mixer(), master_gain=0.5)
    samples = np.resize(np.array([-3.0, -1.0, 0.0, 1.0, 3.0]), (48_000, 1))
    engine.speech = SpeechPlayback(
        segments=[SpeechSegment(start=0, data=samples)], level=1
    )
    engine.recorder = Recording(AudioFileWriter(path, 48_000, 1))
    out = np.empty(samples.shape, dtype=dtype)
    engine.callback(out, len(out), 0.0, None)
    engine.recorder.close()
    limits = np.iinfo(dtype)
    zero = 128 if dtype == 'uint8' else 0
    half = 1 << (limits.bits - 2)
    expected = [limits.min, zero - half, zero, zero + half, limits.max]
    np.testing.assert_array_equal(out, np.resize(expected, out.shape))
    audio, rate = soundfile.read(path, always_2d=True)
    assert rate == 48_000
    np.testing.assert_allclose(audio, np.clip(samples / 2, -1, 1), atol=1 / 32768)


def test_test_sheet_renders_preset_sections(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(preset, 'USER_PRESETS', tmp_path)
    (tmp_path / 'first.toml').write_text('max_gap = 1.0\n')
    (tmp_path / 'second.toml').write_text('max_gap = 2.0\n')
    speech_data = np.ones((SAMPLE_RATE // 2, 1), dtype=np.float32)

    def render_speech(_: SpeechRequest) -> SpeechPlayback:
        return SpeechPlayback(
            segments=[SpeechSegment(start=0, data=speech_data)], level=0.5
        )

    monkeypatch.setattr(test_sheet, 'render_speech', render_speech)
    path = tmp_path / 'test-sheet.wav'

    app = App(text=[])
    test_sheet.render_test_sheet(
        path, app, test_sheet.prepare_test_sheet(app, ['first', 'second'])
    )

    data, sample_rate = soundfile.read(path, always_2d=True)
    assert sample_rate == SAMPLE_RATE
    assert len(data) == SAMPLE_RATE * 9
    np.testing.assert_allclose(data[:SAMPLE_RATE], 0)
    np.testing.assert_allclose(
        data[SAMPLE_RATE : SAMPLE_RATE + SAMPLE_RATE // 2], 0.5, atol=1e-4
    )
    np.testing.assert_allclose(
        data[SAMPLE_RATE + SAMPLE_RATE // 2 : SAMPLE_RATE * 4], 0
    )


def test_test_sheet_preserves_live_app_state(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(preset, 'USER_PRESETS', tmp_path)
    (tmp_path / 'changed.toml').write_text('max_gap = 1.0\n')
    monkeypatch.setattr(test_sheet, 'render_speech', lambda _: None)
    app = App(
        text=[
            CharPress('a', time=0),
            CharPress('a', False, time=10),
        ],
        max_gap=3.0,
        preset='original',
    )
    char_presses = list(app.char_presses)

    test_sheet.render_test_sheet(
        tmp_path / 'test-sheet.wav',
        app,
        test_sheet.prepare_test_sheet(app, ['changed']),
    )

    assert app.preset == 'original'
    assert app.max_gap == 3.0
    assert app.char_presses == char_presses


def test_synchronized_oscillators_use_mixer_frame_count(
    file_regression: FileRegressionFixture,
) -> None:
    voice = Voice(
        frequency=480,
        sample_rate=48_000,
        oscillator=Oscillator(waveform=Waveform.sine),
    )
    mixer = Mixer(voice_maker=lambda _: voice, synchronize_oscillators=True)

    mixer.render(125)
    mixer.apply(NotePress(0))

    audio = mixer.render(SAMPLE_COUNT)
    frames = np.arange(SAMPLE_COUNT)
    expected = np.sin(2 * np.pi * (frames + 125) / 100) * np.clip(frames / 4096, 0, 1)
    np.testing.assert_allclose(audio[:, 0], expected / 4, atol=1e-10, rtol=1e-9)
    file_regression.check(_wav(audio), binary=True, extension='.wav')


def test_unsynchronized_oscillators_start_at_zero(
    file_regression: FileRegressionFixture,
) -> None:
    voice = Voice(
        frequency=480,
        sample_rate=48_000,
        oscillator=Oscillator(waveform=Waveform.sine),
    )
    mixer = Mixer(voice_maker=lambda _: voice)

    mixer.render(125)
    mixer.apply(NotePress(0))

    audio = mixer.render(SAMPLE_COUNT)
    frames = np.arange(SAMPLE_COUNT)
    expected = np.sin(2 * np.pi * frames / 100) * np.clip(frames / 4096, 0, 1)
    np.testing.assert_allclose(audio[:, 0], expected / 4, atol=1e-10, rtol=1e-9)
    file_regression.check(_wav(audio), binary=True, extension='.wav')


def test_configure_sets_synchronized_oscillators() -> None:
    engine = AudioEngine(mixer=_mixer())
    engine.submit(
        Configure(
            voice_maker=_voice_maker,
            polyphony=Polyphony(),
            synchronize_oscillators=True,
        )
    )

    engine.callback(np.zeros((4, 1)), 4, 0.0, None)

    assert engine.mixer.synchronize_oscillators


class _EngineStream:
    instances: list['_EngineStream'] = []

    def __init__(self, callback: Callable[..., None], **_: object) -> None:
        self.callback = callback
        self.active = False
        self.closed = False
        self.aborted = False
        self.samplerate = 44_100
        self.channels = 1
        self.options = _
        self.blocksize = _.get('blocksize')
        self.dtype = _.get('dtype')
        self.device = _.get('device')
        self.latency = 0.01
        self.instances.append(self)

    def start(self) -> None:
        self.active = True

    def stop(self) -> None:
        self.active = False

    def abort(self) -> None:
        self.aborted = True
        self.active = False

    def close(self) -> None:
        self.closed = True


class _FailingEngineStream(_EngineStream):
    def start(self) -> None:
        raise PortAudioError('device unavailable')


class _FailingOpenStream:
    def __init__(self, **_: object) -> None:
        raise PortAudioError('cannot open device')


class _FailingMixer(Mixer):
    def render(self, *_: object, **__: object) -> np.ndarray:
        raise ValueError('cannot render block')


def test_stream_failure_is_recorded(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _FailingEngineStream)
    engine = AudioEngine(mixer=_mixer())

    with pytest.raises(PortAudioError, match='device unavailable'):
        engine.start()

    assert engine.diagnostics.stream_errors == ['device unavailable']
    assert _EngineStream.instances[0].closed
    assert 'stream' not in engine.__dict__


def test_stream_open_failure_leaves_engine_stopped(monkeypatch) -> None:
    monkeypatch.setattr(sounddevice, 'OutputStream', _FailingOpenStream)
    engine = AudioEngine(mixer=_mixer())

    with pytest.raises(PortAudioError, match='cannot open device'):
        engine.start()

    assert engine.diagnostics.stream_errors == ['cannot open device']
    assert 'stream' not in engine.__dict__


def test_player_rolls_back_failed_stream_open(monkeypatch) -> None:
    monkeypatch.setattr(sounddevice, 'OutputStream', _FailingOpenStream)
    player = Player()

    assert not player.start(0)
    assert not player.pressed_notes
    assert player.engine.diagnostics.stream_errors == ['cannot open device']
    assert 'stream' not in player.engine.__dict__


def test_player_recording_uses_integer_stream_sample_rate(
    monkeypatch, tmp_path
) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    sample_rates: list[int] = []

    class Writer:
        def __init__(
            self,
            path: object,
            sample_rate: int,
            channels: int,
            comment: Callable[[], str] | None,
            append: bool,
        ) -> None:
            sample_rates.append(sample_rate)

        def close(self) -> None:
            pass

    monkeypatch.setattr('tuney.audio.player.AudioFileWriter', Writer)
    player = Player()
    player.engine.stream.samplerate = 44_100.0

    player.start_recording(tmp_path / 'out.wav')
    player.stop_recording()

    assert sample_rates == [44_100]


def test_callback_failure_is_recorded() -> None:
    engine = AudioEngine(mixer=_FailingMixer(voice_maker=_voice_maker))
    engine.submit(NotePress(0))

    with pytest.raises(CallbackAbort):
        engine.callback(np.zeros((4, 1)), 4, 0.0, None)

    engine.process_notifications()
    engine.diagnostics.record_callback_status('underflow')
    report = engine.diagnostics.playback_report()
    assert [r.detail for r in report.failures] == ['cannot render block']
    assert [r.key for r in report.warnings] == ['status']
    assert engine.diagnostics.take_errors() == ['cannot render block']
    assert engine.diagnostics.playback_report().ok


@pytest.mark.parametrize('error', [OSError('device lost'), MemoryError('no memory')])
def test_unexpected_callback_failure_releases_waiter(error: Exception) -> None:
    class FailingMixer(Mixer):
        def render(self, *_: object, **__: object) -> np.ndarray:
            raise error

    engine = AudioEngine(mixer=FailingMixer(voice_maker=_voice_maker))
    engine.submit(NotePress(0))

    with pytest.raises(type(error), match=str(error)):
        engine.callback(np.zeros((4, 1)), 4, 0.0, None)

    assert engine.playback_complete.is_set()
    with pytest.raises(RuntimeError, match=str(error)):
        engine.wait()


def test_engine_records_rendered_callback_block(tmp_path) -> None:
    path = tmp_path / 'out.wav'
    engine = AudioEngine(mixer=_mixer())
    engine.recorder = Recording(AudioFileWriter(path, SAMPLE_RATE, 1))
    engine.submit(NotePress(0))
    out = np.zeros((SAMPLE_RATE, 1), dtype=np.float32)

    engine.callback(out, len(out), None, None)
    engine.recorder.close()
    audio, sample_rate = soundfile.read(path, always_2d=True)

    assert sample_rate == SAMPLE_RATE
    assert len(audio) == len(out)
    assert audio.any()


def test_audio_file_writer_appends_to_existing_file(tmp_path) -> None:
    path = tmp_path / 'out.wav'
    first = np.ones((SAMPLE_COUNT, 1), dtype=np.float32) * 0.25
    second = np.ones((SAMPLE_COUNT, 1), dtype=np.float32) * 0.5
    writer = AudioFileWriter(path, SAMPLE_RATE, 1)
    writer.write(first)
    writer.close()

    writer = AudioFileWriter(path, SAMPLE_RATE, 1, append=True)
    writer.write(second)
    writer.close()

    audio, sample_rate = soundfile.read(path, always_2d=True)

    assert sample_rate == SAMPLE_RATE
    assert len(audio) == SAMPLE_COUNT * 2
    np.testing.assert_allclose(audio[:SAMPLE_COUNT], first, atol=1e-4)
    np.testing.assert_allclose(audio[SAMPLE_COUNT:], second, atol=1e-4)


class _UnsupportedCommentFile:
    @property
    def comment(self) -> str:
        return ''

    @comment.setter
    def comment(self, _: str) -> None:
        raise soundfile.LibsndfileError(
            0, 'Error : File type does not support string data.'
        )


class _FailingCommentFile:
    @property
    def comment(self) -> str:
        return ''

    @comment.setter
    def comment(self, _: str) -> None:
        raise soundfile.LibsndfileError(0, 'Error : another failure.')


def test_audio_file_writer_skips_comment_for_unsupported_formats() -> None:
    writer = object.__new__(AudioFileWriter)
    writer.file = _UnsupportedCommentFile()

    writer._set_comment('metadata')


def test_audio_file_writer_raises_unexpected_comment_errors() -> None:
    writer = object.__new__(AudioFileWriter)
    writer.file = _FailingCommentFile()

    with pytest.raises(soundfile.LibsndfileError, match='another failure'):
        writer._set_comment('metadata')


def test_player_uses_one_stream_for_polyphony(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    player = Player()

    assert player.start(0)
    assert player.start(7)
    assert len(_EngineStream.instances) == 1

    out = np.zeros((128, 1), dtype=np.float32)
    player.engine.callback(out, len(out), None, None)

    assert player.engine.mixer.pressed_notes == [0, 7]
    assert all(
        state.definition.sample_rate == 44_100
        for state in player.engine.mixer.voices.values()
    )


def test_player_steals_oldest_voice_at_max_polyphony(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    player = Player(sound=Sound(polyphony=Polyphony(max_voices=1)))

    assert player.start(0)
    assert player.start(7)

    out = np.zeros((128, 1), dtype=np.float32)
    player.engine.callback(out, len(out), None, None)

    assert player.pressed_notes == [7]
    assert player.engine.mixer.pressed_notes == [7]
    assert player.engine.mixer.voices[0].release_frame is not None
    assert 7 in player.engine.mixer.voices


def test_audio_command_overflow_rejects_press_but_keeps_release_and_stop(
    monkeypatch,
) -> None:
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    player = Player()
    engine = player.engine
    configure = Configure(
        voice_maker=player.voice_maker, polyphony=player.sound.polyphony
    )
    for _ in range(MAX_AUDIO_COMMANDS):
        assert engine.submit(configure)

    assert not player.start(0)
    assert player.pressed_notes == []
    assert engine.submit(NotePress(0, False))
    assert engine.submit(StopAll())
    assert len(engine.commands) <= MAX_AUDIO_COMMANDS


def test_audio_callback_processes_bounded_command_batch() -> None:
    engine = AudioEngine(mixer=_mixer())
    configure = Configure(voice_maker=engine.voice_maker, polyphony=Polyphony())
    for _ in range(COMMANDS_PER_CALLBACK + 1):
        assert engine.submit(configure)

    engine.callback(np.zeros((32, 1)), 32, None, None)

    assert len(engine.commands) == 1
    engine.callback(np.zeros((32, 1)), 32, None, None)
    assert not engine.commands


def test_player_counts_binaural_notes_as_two_voices(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    player = Player(
        sound=Sound(binaural=Binaural(enable=True), polyphony=Polyphony(max_voices=3))
    )

    assert player.start(0)
    assert player.start(7)

    out = np.zeros((128, 2), dtype=np.float32)
    player.engine.callback(out, len(out), None, None)

    assert player.pressed_notes == [7]
    assert player.engine.mixer.pressed_notes == [7]
    assert list(player.engine.mixer.voices) == [7]


def test_player_uses_scale_note_subset_for_frequencies() -> None:
    chromatic = Player(sound=Sound(note_offset=0))
    white_notes = Player(sound=Sound(note_offset=0), scale=Scale(notes='ABCDEFG'))

    assert white_notes.voice_maker(1).frequency == chromatic.voice_maker(2).frequency


def test_player_applies_oscillator_key_scaling_to_voice_gain() -> None:
    player = Player(
        sound=Sound(
            note_offset=0,
            gain=0.25,
            oscillator=Oscillator(key_scale_note=12, key_scale=6),
        )
    )

    assert player.voice_maker(24).gain == pytest.approx(0.25 * 10 ** (6 / 20))


def test_player_forces_stereo_for_binaural_sound() -> None:
    player = Player(sound=Sound(binaural=Binaural(enable=True)))

    assert player.channels == 2
    assert player.engine.device.channels == 2
    assert player.voice_maker(0).binaural.enable
    assert player.engine.master_gain == 1.0


def test_player_updates_cached_engine_channels_for_binaural_sound() -> None:
    player = Player()
    engine = player.engine
    player.sound.binaural.enable = True

    player.sync_engine_device()

    assert player.engine is engine
    assert player.engine.device.channels == 2


def test_player_updates_live_master_gain() -> None:
    player = Player()
    _ = player.engine

    player.set_master_gain(0.5)

    assert player.sound.master_gain == 0.5
    assert player.engine.master_gain == 0.5


def test_player_preserves_live_master_gain_for_binaural_sound() -> None:
    player = Player(sound=Sound(binaural=Binaural(enable=True)))
    _ = player.engine

    player.set_master_gain(0.5)

    assert player.sound.master_gain == 0.5
    assert player.engine.master_gain == 0.5


def test_device_change_restarts_active_stream(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    player = Player()
    player.start(0)
    first = _EngineStream.instances[0]

    player.device.device = 'speaker'
    player.device.notify_change()

    second = _EngineStream.instances[1]
    assert first.closed
    assert second.active
    assert second.options['device'] == 'speaker'
    assert not player.pressed_notes
    assert not player.engine.mixer.voices

    player.device.device = 'headphones'
    player.device.notify_change()

    assert second.closed
    assert _EngineStream.instances[2].active
    assert _EngineStream.instances[2].options['device'] == 'headphones'


def test_duplicate_output_device_name_uses_device_index(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    monkeypatch.setattr(
        device.sounddevice,
        'query_devices',
        lambda: [
            {'name': 'speaker', 'max_output_channels': 2},
            {'name': 'speaker', 'max_output_channels': 2},
        ],
    )

    def query_device_info(_: object) -> object:
        raise PortAudioError('no host api')

    monkeypatch.setattr(sounddevice, 'query_devices', query_device_info)

    Player(device=Device(device='speaker')).start(0)

    assert _EngineStream.instances[0].options['device'] == 0


def test_player_passes_buffer_size_to_output_stream(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)

    Player(buffer_size=64).start(0)

    assert _EngineStream.instances[0].options['blocksize'] == 64


def test_stream_logging_includes_device_details(monkeypatch, caplog) -> None:
    _EngineStream.instances.clear()
    caplog.set_level('INFO', logger='tuney.app.platform_info')
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    monkeypatch.setattr(sounddevice, 'default', {'device': [None, 'speaker']})

    def query_devices(device: object = None) -> object:
        if device is None:
            return [{'name': 'speaker', 'max_output_channels': 2}]
        return {'name': device, 'max_output_channels': 2}

    monkeypatch.setattr(sounddevice, 'query_devices', query_devices)

    Player(device=Device(device='speaker', dtype='float32')).start(0)

    log = '\n'.join(caplog.messages)
    assert "'requested_device': 'speaker'" in log
    assert "'resolved_device': 'speaker'" in log
    assert "'dtype': 'float32'" in log
    assert "'sounddevice_defaults': {'device': [None, 'speaker']}" in log
    assert (
        "'resolved_device_info': {'name': 'speaker', 'max_output_channels': 2}" in log
    )
    assert "'latency': 0.01" in log


def test_mixer_steals_oldest_voice_at_max_polyphony() -> None:
    voice = Voice(fade_in=0, oscillator=Oscillator(waveform=Waveform.triangle))
    mixer = Mixer(voice_maker=lambda _: voice)
    for note_number in range(mixer.polyphony.max_voices):
        assert mixer.apply(NotePress(note_number))

    assert mixer.apply(NotePress(mixer.polyphony.max_voices))
    assert mixer.pressed_notes == list(range(1, mixer.polyphony.max_voices + 1))
    assert mixer.voices[0].release_frame is not None

    out = mixer.render(48_000, np.float32)

    assert np.all(np.isfinite(out))


def test_mixer_counts_binaural_notes_as_two_voices() -> None:
    voice = Voice(
        fade_in=0,
        oscillator=Oscillator(waveform=Waveform.triangle),
        binaural=Binaural(enable=True),
    )
    mixer = Mixer(voice_maker=lambda _: voice, polyphony=Polyphony(max_voices=3))

    assert mixer.apply(NotePress(0))
    assert mixer.apply(NotePress(7))
    assert mixer.pressed_notes == [7]
    assert mixer.voices[0].release_frame is not None
    assert 7 in mixer.voices


def test_envelope_duration_is_stable_across_sample_rates_and_blocks() -> None:
    def render(sample_rate: int, block_size: int) -> np.ndarray:
        state = VoiceRenderer.start(
            Voice(
                frequency=100,
                fade_in=0.1,
                fade_out=0.1,
                oscillator=Oscillator(waveform=Waveform.sine),
                sample_rate=sample_rate,
            ).definition
        )
        release_frame = sample_rate // 10
        sample_count = sample_rate // 5
        blocks: list[np.ndarray] = []
        rendered = 0
        while rendered < sample_count:
            if rendered == release_frame:
                state.release()
            frame_size = min(
                block_size,
                release_frame - rendered if rendered < release_frame else sample_count,
                sample_count - rendered,
            )
            blocks.append(state.render(frame_size))
            rendered += frame_size
        return np.concatenate(blocks)

    at_48_khz = render(48_000, 997)
    at_96_khz = render(96_000, 1_024)

    np.testing.assert_allclose(at_48_khz, at_96_khz[::2], atol=1e-12)


def test_voice_holds_early_release_until_minimum_note_time() -> None:
    state = VoiceRenderer.start(
        Voice(
            fade_in=0,
            fade_out=0,
            minimum_note_time=0.5,
            oscillator=Oscillator(waveform=Waveform.triangle),
            sample_rate=SAMPLE_RATE,
        ).definition
    )

    state.render(1)
    state.release()
    state.render(SAMPLE_RATE // 2 - 2)

    assert not state.complete

    state.render(1)

    assert state.complete


def test_square_wave_renders_with_float_envelope() -> None:
    state = VoiceRenderer.start(
        Voice(
            fade_in=0.1,
            oscillator=Oscillator(waveform=Waveform.square),
            sample_rate=SAMPLE_RATE,
        ).definition
    )

    out = state.render(128)

    assert out.dtype == float
    assert np.max(np.abs(out)) <= 1


def test_mixer_maps_mono_signal_to_each_channel() -> None:
    mixer = _mixer()
    mixer.apply(NotePress(0))

    out = mixer.render(48_000, np.float32, channels=3)

    assert out.shape == (48_000, 3)
    np.testing.assert_array_equal(out[:, 0], out[:, 1])
    np.testing.assert_array_equal(out[:, 1], out[:, 2])


def test_mixer_maps_binaural_signal_to_mono_channel() -> None:
    voice = Voice(
        oscillator=Oscillator(waveform=Waveform.sine),
        binaural=Binaural(enable=True),
    )
    mixer = Mixer(voice_maker=lambda _: voice)
    mixer.apply(NotePress(0))

    out = mixer.render(4096, np.float32, channels=1)

    assert out.shape == (4096, 1)
    assert np.all(np.isfinite(out))


def test_mixer_does_not_clip_floating_point_output() -> None:
    voice = Voice(
        fade_in=0,
        gain=2,
        oscillator=Oscillator(waveform=Waveform.square),
        sample_rate=SAMPLE_RATE,
    )
    mixer = Mixer(voice_maker=lambda _: voice, polyphony=Polyphony(headroom=1))
    mixer.apply(NotePress(0))

    out = mixer.render(128, np.float32)

    assert out.max() == 2


def test_binaural_voice_splits_frequencies_across_stereo_channels(
    file_regression: FileRegressionFixture,
) -> None:
    voice = Voice(
        frequency=100,
        sample_rate=SAMPLE_RATE,
        oscillator=Oscillator(waveform=Waveform.sine),
        binaural=Binaural(enable=True, frequency=20, width=1),
    )
    mixer = Mixer(voice_maker=lambda _: voice)
    mixer.apply(NotePress(0))

    out = mixer.render(SAMPLE_RATE, np.float32, channels=2)

    assert out.shape == (SAMPLE_RATE, 2)
    frames = np.arange(SAMPLE_RATE)
    expected = (
        np.sin(2 * np.pi * frames[:, None] * np.array([90, 110]) / SAMPLE_RATE)
        * np.clip(frames[:, None] / 4096, 0, 1)
        / 4
    )
    np.testing.assert_allclose(out, expected, atol=1e-8, rtol=1e-6)
    assert not np.allclose(out[:, 0], out[:, 1])
    file_regression.check(_wav(out), binary=True, extension='.wav')


def test_binaural_voice_is_not_changed_by_later_config_edits() -> None:
    binaural = Binaural(enable=True)
    voice = Voice(
        frequency=100,
        sample_rate=SAMPLE_RATE,
        oscillator=Oscillator(waveform=Waveform.sine),
        binaural=binaural,
    )
    state = VoiceRenderer.start(voice.definition)

    state.render(128)
    binaural.enable = False
    out = state.render(128)

    assert out.shape == (128, 2)


def test_centered_binaural_width_mixes_both_frequencies_to_both_channels() -> None:
    state = VoiceRenderer.start(
        Voice(
            frequency=100,
            sample_rate=SAMPLE_RATE,
            oscillator=Oscillator(waveform=Waveform.sine),
            binaural=Binaural(enable=True, frequency=20, width=0),
        ).definition
    )

    out = state.render(SAMPLE_RATE)

    assert out.shape == (SAMPLE_RATE, 2)
    np.testing.assert_allclose(out[:, 0], out[:, 1])


def test_engine_applies_stop_all_on_next_block() -> None:
    engine = AudioEngine(mixer=_mixer())
    engine.submit(NotePress(0))
    engine.submit(StopAll())
    out = np.zeros((4_800, 1), dtype=np.float32)

    engine.callback(out, len(out), None, None)

    assert not engine.mixer.pressed_notes
    assert engine.mixer.voices

    out = np.zeros((24_000, 1), dtype=np.float32)
    engine.callback(out, len(out), None, None)

    assert not engine.mixer.voices
    assert engine.playback_complete.is_set()


def test_engine_mixes_speech_playback() -> None:
    engine = AudioEngine(mixer=_mixer())
    speech_playback = SpeechPlayback(
        segments=[
            SpeechSegment(start=0, data=np.ones((8, 1), dtype=np.float32) * 0.25)
        ],
        level=2.0,
    )
    engine.submit(PlaySpeech(speech=speech_playback))
    out = np.zeros((4, 1), dtype=np.float32)

    engine.callback(out, len(out), None, None)

    np.testing.assert_allclose(out, 0.5)
    assert engine.speech is speech_playback


def test_engine_clears_speech_playback_when_complete() -> None:
    engine = AudioEngine(mixer=_mixer())
    speech_playback = SpeechPlayback(
        segments=[SpeechSegment(start=0, data=np.ones((4, 1), dtype=np.float32))],
        level=1.0,
    )
    engine.submit(PlaySpeech(speech=speech_playback))

    engine.callback(np.zeros((8, 1), dtype=np.float32), 8, None, None)

    assert engine.speech is None


def test_engine_stop_all_clears_speech_playback() -> None:
    engine = AudioEngine(mixer=_mixer())
    engine.submit(
        PlaySpeech(
            speech=SpeechPlayback(
                segments=[SpeechSegment(start=0, data=np.ones((8, 1)))], level=1.0
            )
        )
    )
    engine.submit(StopAll())

    engine.callback(np.zeros((4, 1)), 4, None, None)

    assert engine.speech is None


def test_speech_renderer_selects_voice(monkeypatch, tmp_path) -> None:
    calls = []

    class Engine:
        def getProperty(self, name: str) -> object:
            if name == 'voices':
                return [
                    SimpleNamespace(id='voice-1', name='First'),
                    SimpleNamespace(id='voice-2', name='Second'),
                ]
            raise AssertionError(name)

        def setProperty(self, name: str, value: object) -> None:
            calls.append((name, value))

        def save_to_file(self, _: str, path: str) -> None:
            soundfile.write(path, np.zeros(SAMPLE_RATE), SAMPLE_RATE)

        @staticmethod
        def runAndWait() -> None:
            pass

    monkeypatch.setitem(
        sys.modules,
        'pyttsx3',
        SimpleNamespace(init=lambda: Engine()),
    )
    speech._render_speech('hello', 200, tmp_path / 'speech.wav', 'Second')

    assert ('voice', 'voice-2') in calls


@pytest.mark.parametrize('output_missing', [True, False])
def test_render_speech_reports_missing_phrase_audio(
    monkeypatch, output_missing
) -> None:
    monkeypatch.setattr(
        speech,
        '_render_speech',
        lambda *_: None if output_missing else SimpleNamespace(frames=0),
    )
    request = speech.SpeechRequest(
        phrases=[speech.SpeechPhrase(text='Hello', start=0)],
        sample_rate=48_000,
        level=1,
        speed=1,
        voice=None,
    )
    with pytest.raises(RuntimeError, match="phrase 1: 'Hello'"):
        speech.render_speech(request)


def test_render_speech_aligns_phrases_without_stretching(monkeypatch) -> None:
    def render(
        text: str, _rate: int, path: Path, _voice: str | None
    ) -> speech._SpeechFile | None:
        values = {'a': 0.25, 'b': 0.5}
        soundfile.write(path, np.full(SAMPLE_RATE, values[text]), SAMPLE_RATE)
        return speech._SpeechFile(
            path=path, sample_rate=SAMPLE_RATE, frames=SAMPLE_RATE, channels=1
        )

    monkeypatch.setattr(speech, '_render_speech', render)

    playback = speech.render_speech(
        SpeechRequest(
            phrases=[
                SpeechPhrase(text='a', start=0.0),
                SpeechPhrase(text='b', start=0.5),
            ],
            sample_rate=SAMPLE_RATE,
            level=1.0,
            speed=1.0,
            voice=None,
        )
    )

    assert playback is not None
    assert playback.total_frames == SAMPLE_RATE * 3 // 2
    np.testing.assert_allclose(playback.render(SAMPLE_RATE // 2, np.float32, 1), 0.25)
    np.testing.assert_allclose(playback.render(SAMPLE_RATE // 2, np.float32, 1), 0.75)
    np.testing.assert_allclose(playback.render(SAMPLE_RATE // 2, np.float32, 1), 0.5)


def test_speech_uses_one_mapping_and_cleans_up_on_disk_shortage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths: list[Path] = []

    def render(
        text: str, rate: int, path: Path, voice: str | None
    ) -> speech._SpeechFile:
        paths.append(path)
        soundfile.write(path, np.zeros(SAMPLE_RATE), SAMPLE_RATE)
        return speech._SpeechFile(
            path=path, sample_rate=SAMPLE_RATE, frames=SAMPLE_RATE, channels=1
        )

    monkeypatch.setattr(speech, '_render_speech', render)
    request = SpeechRequest(
        phrases=[SpeechPhrase(text=str(i), start=i) for i in range(32)],
        sample_rate=SAMPLE_RATE,
        level=1,
        speed=1,
        voice=None,
    )
    playback = speech.render_speech(request)
    assert playback is not None
    assert len({id(s.data._mmap) for s in playback.segments}) == 1
    assert sum(s.data.nbytes for s in playback.segments) == 32 * SAMPLE_RATE * 8
    paths.clear()
    monkeypatch.setattr(
        speech,
        'disk_usage',
        lambda _: SimpleNamespace(free=0 if len(paths) > 1 else 1_000_000),
    )
    with pytest.raises(speech.SpeechRenderError, match='disk space'):
        speech.render_speech(request)
    assert len(paths) == 2 and not paths[0].parent.exists()


def test_render_speech_scales_phrase_duration(monkeypatch) -> None:
    rates = []

    def render(
        _text: str, rate: int, path: Path, _voice: str | None
    ) -> speech._SpeechFile | None:
        rates.append(rate)
        soundfile.write(path, np.ones(SAMPLE_RATE), SAMPLE_RATE)
        return speech._SpeechFile(
            path=path, sample_rate=SAMPLE_RATE, frames=SAMPLE_RATE, channels=1
        )

    monkeypatch.setattr(speech, '_render_speech', render)

    playback = speech.render_speech(
        SpeechRequest(
            phrases=[SpeechPhrase(text='a', start=0.0)],
            sample_rate=SAMPLE_RATE,
            level=1.0,
            speed=0.8,
            voice=None,
        )
    )

    assert playback is not None
    assert rates == [200]
    assert playback.total_frames == SAMPLE_RATE * 5 // 4


def test_render_speech_keeps_distant_phrase_sparse(monkeypatch) -> None:
    def render(
        _text: str, _rate: int, path: Path, _voice: str | None
    ) -> speech._SpeechFile:
        soundfile.write(path, np.full(SAMPLE_RATE, 0.25), SAMPLE_RATE)
        return speech._SpeechFile(
            path=path, sample_rate=SAMPLE_RATE, frames=SAMPLE_RATE, channels=1
        )

    monkeypatch.setattr(speech, '_render_speech', render)
    playback = speech.render_speech(
        SpeechRequest(
            phrases=[SpeechPhrase(text='later', start=3600)],
            sample_rate=SAMPLE_RATE,
            level=1,
            speed=1,
            voice=None,
        )
    )

    assert playback is not None
    assert playback.total_frames == 3601 * SAMPLE_RATE
    assert len(playback.segments[0].data) == SAMPLE_RATE
    np.testing.assert_array_equal(playback.render(1024, np.float32, 1), 0)
    playback.position = 3600 * SAMPLE_RATE
    np.testing.assert_allclose(playback.render(1024, np.float32, 1), 0.25)


def test_player_uses_prepared_speech_at_loop_start(monkeypatch) -> None:
    class Stream:
        samplerate = SAMPLE_RATE

    class Engine:
        stream = Stream()

        def __init__(self) -> None:
            self.commands: list[object] = []
            self.starts = 0

        def submit(self, command: object) -> None:
            self.commands.append(command)

        def start(self) -> None:
            self.starts += 1

    playback = SpeechPlayback(
        segments=[SpeechSegment(start=0, data=np.ones((8, 1), dtype=np.float32))],
        level=1.0,
    )
    player = Player()
    engine = Engine()
    player.__dict__['engine'] = engine
    request = player.speech_request(
        [SpeechPhrase(text='a', start=0.0)], 1.0, 0.8, 'Alex'
    )
    player.prepared_speech.request = request
    player.prepared_speech.playback = playback
    monkeypatch.setattr(
        'tuney.audio.player.render_speech',
        lambda _: pytest.fail('prepared speech was not used'),
    )

    player.start_speech([SpeechPhrase(text='a', start=0.0)], 1.0, 0.8, 'Alex')

    assert engine.commands == [PlaySpeech(speech=playback)]
    assert engine.starts == 1


def test_engine_waits_for_final_audio_block(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    engine = AudioEngine(mixer=_mixer())
    engine.submit(NotePress(0))
    engine.submit(StopAll())
    engine.start()
    waiting = Event()

    def wait() -> None:
        waiting.set()
        engine.wait()

    thread = Thread(target=wait)
    thread.start()
    waiting.wait()

    assert thread.is_alive()
    assert engine.stream.active

    engine.callback(np.zeros((30_000, 1)), 30_000, None, None)
    thread.join(timeout=1)

    assert not thread.is_alive()
    assert not engine.stream.active


def test_engine_wait_timeout_stops_stream_without_callback(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    engine = AudioEngine(mixer=_mixer())
    engine.submit(NotePress(0))
    engine.submit(StopAll())
    engine.start()

    with pytest.raises(TimeoutError, match='audio may be incomplete'):
        engine.wait(0.01)

    assert not engine.stream.active
    assert engine.stream.aborted


def test_engine_wait_detects_stalled_audio_callback(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    monkeypatch.setattr('tuney.audio.engine.AUDIO_CALLBACK_POLL_SECONDS', 0.01)
    monkeypatch.setattr('tuney.audio.engine.AUDIO_CALLBACK_STALL_SECONDS', 0.01)
    engine = AudioEngine(mixer=_mixer())
    engine.start()
    engine.last_callback_at = 0

    with pytest.raises(TimeoutError, match='audio may be incomplete'):
        engine.wait()

    assert not engine.stream.active
    assert engine.stream.aborted


def test_engine_wait_ignores_inactive_stream(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    engine = AudioEngine(mixer=_mixer())

    _ = engine.stream
    engine.wait()

    assert not engine.stream.active


def test_engine_close_does_not_open_unused_stream(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    engine = AudioEngine(mixer=_mixer())

    engine.close()

    assert not _EngineStream.instances


def test_engine_close_closes_existing_stream(monkeypatch) -> None:
    _EngineStream.instances.clear()
    monkeypatch.setattr(sounddevice, 'OutputStream', _EngineStream)
    engine = AudioEngine(mixer=_mixer())

    engine.start()
    engine.close()

    assert _EngineStream.instances[0].closed

    engine.start()

    assert len(_EngineStream.instances) == 2
    assert _EngineStream.instances[1].active
