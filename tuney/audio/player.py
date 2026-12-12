from __future__ import annotations

from _thread import LockType
from collections.abc import Callable
from functools import cached_property, partial
from pathlib import Path
from threading import Lock, Thread

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from ufor.number import NoteNumber

from ..app.platform_info import instrument, report_error, trace
from ..app.runnable import start_thread
from ..scale.scale import Scale
from ..scale.tuning import Tuning
from .device import Device
from .engine import AudioEngine, Configure, PlaySpeech, StopAll
from .mixer import Mixer, NotePress
from .output_file import AudioFileWriter, render_file
from .recording import Recording
from .sound import Sound
from .speech import SpeechPhrase, SpeechPlayback, SpeechRequest, render_speech
from .voice import Voice


class PreparedSpeech(BaseModel):
    request: SpeechRequest | None = None
    playback: SpeechPlayback | None = None
    worker: Thread | None = Field(default=None, exclude=True)
    _lock: LockType = PrivateAttr(default_factory=Lock)
    _pending: SpeechRequest | None = PrivateAttr(None)
    _waiting_replay: (
        tuple[SpeechRequest, Callable[[SpeechPlayback | None, str | None], None]] | None
    ) = PrivateAttr(None)

    def prepare(
        self,
        request: SpeechRequest,
        ready: Callable[[SpeechPlayback | None, str | None], None] | None = None,
    ) -> None:
        with self._lock:
            if ready is None:
                self._pending = request
            else:
                self._waiting_replay = (request, ready)
            if self.worker is None:
                self.worker = start_thread(self._render_pending)

    def take(self, request: SpeechRequest) -> SpeechPlayback | None:
        with self._lock:
            if self.request != request:
                return None
            playback, self.playback = self.playback, None
            return playback

    def _render_pending(self) -> None:
        try:
            self._drain_requests()
        finally:
            with self._lock:
                self.worker = None
                if self._pending is not None or self._waiting_replay is not None:
                    self.worker = start_thread(self._render_pending)

    def _drain_requests(self) -> None:
        while True:
            with self._lock:
                ready = None
                if self._waiting_replay is not None:
                    request, ready = self._waiting_replay
                    self._waiting_replay = None
                elif self._pending is not None:
                    request = self._pending
                else:
                    return
                if self._pending == request:
                    self._pending = None
            playback = self.take(request)
            error = None
            if playback is None:
                try:
                    playback = render_speech(request)
                except (
                    ArithmeticError,
                    AttributeError,
                    ImportError,
                    MemoryError,
                    OSError,
                    RuntimeError,
                    TypeError,
                    ValueError,
                ) as failure:
                    error = str(failure)
            with self._lock:
                if self._pending == request:
                    self._pending = None
                if (
                    self._waiting_replay is not None
                    and self._waiting_replay[0] == request
                ):
                    _, ready = self._waiting_replay
                    self._waiting_replay = None
                elif ready is None and error is None:
                    self.request, self.playback = request, playback
            if ready is not None:
                ready(playback, error)
            elif error is not None:
                report_error(f'Could not prepare speech: {error}')

    model_config = ConfigDict(arbitrary_types_allowed=True)


class Player(BaseModel, frozen=True):
    device: Device = Field(default_factory=Device)
    sound: Sound = Field(default_factory=Sound)
    scale: Scale = Field(default_factory=Scale)
    tuning: Tuning = Field(default_factory=Tuning)
    buffer_size: int = 32
    increase_buffer_size: Callable[[], int] | None = None

    @cached_property
    def pressed_notes(self) -> list[NoteNumber]:
        return []

    @cached_property
    def engine(self) -> AudioEngine:
        mixer = Mixer(
            voice_maker=self.voice_maker,
            polyphony=self.sound.polyphony,
            synchronize_oscillators=self.sound.synchronize_oscillators,
        )
        engine = AudioEngine(
            mixer=mixer,
            master_gain=self.output_gain,
            buffer_size=self.buffer_size,
            increase_buffer_size=self.increase_buffer_size,
            device=(
                self.device.model_copy(update={'channels': self.channels})
                if self.sound.binaural.enable
                else self.device
            ),
        )
        self.device.set_change_callback(self.reconfigure_device)
        return engine

    def set_master_gain(self, master_gain: float) -> None:
        self.sound.master_gain = master_gain
        if 'engine' in self.__dict__:
            self.engine.master_gain = self.output_gain

    def sync_engine_device(self) -> bool:
        if 'engine' not in self.__dict__:
            return False
        device = (
            self.device.model_copy(update={'channels': self.channels})
            if self.sound.binaural.enable
            else self.device
        )
        if self.engine.device != device:
            self.engine.device = device
            self.engine.master_gain = self.output_gain
            self.engine.reconfigure()
            return True
        self.engine.master_gain = self.output_gain
        return False

    def reconfigure_device(self) -> None:
        instrument('player reconfigure device')
        self.pressed_notes.clear()
        synced = self.sync_engine_device()
        try:
            if not synced:
                self.engine.reconfigure()
        except Exception as e:
            if e.__class__.__name__ != 'PortAudioError':
                raise

    def voice_maker(
        self,
        note_number: int,
        sample_rate: int | None = None,
    ) -> Voice:
        scaled_note_number = note_number + self.sound.note_offset
        frequency = self.scale.frequency(self.tuning, scaled_note_number)
        return Voice(
            frequency=frequency,
            gain=self.sound.note_gain(scaled_note_number),
            minimum_note_time=self.sound.minimum_note_time,
            oscillator=self.sound.oscillator,
            sample_rate=sample_rate or self.device.sample_rate or 48_000,
            binaural=self.sound.binaural,
        )

    @property
    def sample_rate(self) -> int:
        return self.device.sample_rate or 48_000

    @property
    def channels(self) -> int:
        if self.sound.binaural.enable:
            return 2
        return self.device.channels or 1

    @property
    def output_gain(self) -> float:
        return self.sound.master_gain

    def render_file(
        self,
        path: Path,
        events: list[tuple[int, NotePress]],
        comment: Callable[[], str] | None = None,
        speech: SpeechPlayback | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        mixer = Mixer(
            voice_maker=partial(self.voice_maker, sample_rate=self.sample_rate),
            channels=self.channels,
            polyphony=self.sound.polyphony,
            synchronize_oscillators=self.sound.synchronize_oscillators,
        )
        render_file(
            path,
            mixer,
            events,
            self.sample_rate,
            self.channels,
            comment,
            self.output_gain,
            speech,
            progress,
        )

    def start_recording(
        self,
        path: Path,
        comment: Callable[[], str] | None = None,
        append: bool = False,
    ) -> None:
        instrument('player start recording', path=path, append=append)
        self.stop_recording()
        stream = self.engine.stream
        self.engine.recorder = Recording(
            AudioFileWriter(
                path, int(stream.samplerate), stream.channels, comment, append
            )
        )

    def stop_recording(self) -> None:
        instrument('player stop recording')
        if recorder := self.engine.recorder:
            try:
                recorder.close()
            finally:
                if not recorder.worker.is_alive():
                    self.engine.recorder = None

    def on_note(self, note_number: NoteNumber, is_press: bool) -> bool:
        trace('player note', note=note_number, is_press=is_press)
        return self.start(note_number) if is_press else self.stop(note_number)

    def start(self, note_number: NoteNumber) -> bool:
        trace('player start note', note=note_number)
        if note_number in self.pressed_notes:
            return False
        self.sync_engine_device()
        remaining = self.pressed_notes.copy()
        stolen_notes: list[NoteNumber] = []
        voice_count = 2 if self.sound.binaural.enable else 1
        while (
            remaining
            and len(remaining) * voice_count + voice_count
            > self.sound.polyphony.max_voices
        ):
            stolen_notes.append(remaining.pop(0))
        try:
            voice_maker = partial(
                self.voice_maker,
                sample_rate=int(self.engine.stream.samplerate),
            )
            commands: list[NotePress | Configure] = [
                Configure(
                    voice_maker=voice_maker,
                    polyphony=self.sound.polyphony,
                    synchronize_oscillators=self.sound.synchronize_oscillators,
                )
            ]
            commands.extend(
                NotePress(stolen_note, False) for stolen_note in stolen_notes
            )
            commands.append(NotePress(note_number))
            if not self.engine.submit_batch(commands):
                return False
            self.pressed_notes[:] = [*remaining, note_number]
            self.engine.start()
            return True
        except Exception as e:
            if e.__class__.__name__ != 'PortAudioError':
                raise
            instrument(
                'player start note portaudio error',
                note=note_number,
                error=str(e),
            )
            self.pressed_notes[:] = [*stolen_notes, *remaining]
            self.engine.close()
            return False

    def stop(self, note_number: NoteNumber) -> bool:
        trace('player stop note', note=note_number)
        if note_number not in self.pressed_notes:
            return False
        self.pressed_notes.remove(note_number)
        self.engine.submit(NotePress(note_number, False))
        return True

    def stop_all(self, finish_speech: bool = False) -> None:
        instrument('player stop all')
        self.pressed_notes.clear()
        if 'engine' in self.__dict__:
            self.engine.submit(StopAll(finish_speech=finish_speech))

    @cached_property
    def prepared_speech(self) -> PreparedSpeech:
        return PreparedSpeech()

    def prepare_speech(
        self, phrases: list[SpeechPhrase], level: float, speed: float, voice: str | None
    ) -> None:
        request = self.speech_request(phrases, level, speed, voice)
        instrument(
            'player prepare speech', phrases=len(phrases), level=level, speed=speed
        )
        self.prepared_speech.prepare(request)

    def start_speech(
        self, phrases: list[SpeechPhrase], level: float, speed: float, voice: str | None
    ) -> SpeechPlayback | None:
        instrument(
            'player start speech', phrases=len(phrases), level=level, speed=speed
        )
        request = self.speech_request(phrases, level, speed, voice)
        speech = self.prepared_speech.take(request) or render_speech(request)
        if speech is not None:
            self.play_speech(speech)

        return speech

    def play_speech(self, speech: SpeechPlayback) -> None:
        self.engine.submit(PlaySpeech(speech=speech))
        self.engine.start()

    def speech_request(
        self, phrases: list[SpeechPhrase], level: float, speed: float, voice: str | None
    ) -> SpeechRequest:
        return SpeechRequest(
            phrases=phrases,
            sample_rate=int(self.engine.stream.samplerate),
            level=level,
            speed=speed,
            voice=voice,
        )

    def close(self) -> None:
        instrument('player close')
        self.pressed_notes.clear()
        if 'engine' in self.__dict__:
            try:
                self.engine.close()
            finally:
                self.stop_recording()

    def wait(self, timeout: float | None = None) -> None:
        instrument('player wait', timeout=timeout)
        if 'engine' in self.__dict__:
            self.engine.wait(timeout)
