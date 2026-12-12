from __future__ import annotations

import sys
from _thread import LockType
from collections import deque
from collections.abc import Callable, Sequence
from functools import cached_property
from queue import Empty, SimpleQueue
from threading import Event, Lock
from time import monotonic
from typing import Protocol, runtime_checkable

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from ufor.number import NoteNumber

from ..app.platform_info import instrument, trace
from .device import Device, output_device
from .diagnostics import AudioDiagnostics
from .mixer import Mixer, NotePress
from .polyphony import Polyphony
from .recording import Recording
from .speech import SpeechPlayback
from .voice import Voice

AUDIO_CALLBACK_STALL_SECONDS = 5.0
AUDIO_CALLBACK_POLL_SECONDS = 1.0
MAX_AUDIO_COMMANDS = 256
COMMANDS_PER_CALLBACK = 32


@runtime_checkable
class Stream(Protocol):
    @property
    def active(self) -> bool: ...

    @property
    def samplerate(self) -> float | int: ...

    @property
    def channels(self) -> int: ...

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def abort(self) -> None: ...

    def close(self) -> None: ...


class Configure(BaseModel, frozen=True):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    voice_maker: Callable[[NoteNumber], Voice]
    polyphony: Polyphony
    synchronize_oscillators: bool = False


class StopAll(BaseModel, frozen=True):
    finish_speech: bool = False


class PreparedNote(BaseModel, frozen=True):
    note: NotePress
    voice: Voice | None = None


class PlaySpeech(BaseModel, frozen=True):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    speech: SpeechPlayback


class AudioEngine(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    _command_lock: LockType = PrivateAttr(default_factory=Lock)

    mixer: Mixer
    master_gain: float = 1.0
    buffer_size: int = 32
    increase_buffer_size: Callable[[], int] | None = Field(default=None, exclude=True)
    device: Device = Field(default_factory=Device)
    diagnostics: AudioDiagnostics = Field(default_factory=AudioDiagnostics)
    recorder: Recording | None = Field(default=None, exclude=True)
    speech: SpeechPlayback | None = Field(default=None, exclude=True)
    stop_when_silent: bool = False
    last_callback_at: float = Field(default_factory=monotonic, exclude=True)

    @cached_property
    def commands(self) -> deque[PreparedNote | Configure | PlaySpeech | StopAll]:
        return deque()

    @cached_property
    def notifications(self) -> SimpleQueue[tuple[bool, str]]:
        return SimpleQueue()

    @cached_property
    def voice_maker(self) -> Callable[[NoteNumber], Voice]:
        return self.mixer.voice_maker

    @cached_property
    def playback_complete(self) -> Event:
        return Event()

    @cached_property
    def stream(self) -> Stream:
        import sounddevice as sd

        kwargs = self.device.model_dump()
        kwargs['samplerate'] = kwargs.pop('sample_rate')
        kwargs['device'] = output_device(kwargs['device'])
        kwargs['blocksize'] = self.buffer_size
        try:
            instrument(
                'audio stream create',
                requested_device=self.device.device,
                resolved_device=kwargs['device'],
                sample_rate=kwargs['samplerate'],
                channels=kwargs['channels'],
                dtype=_display_value(kwargs['dtype']),
                blocksize=kwargs['blocksize'],
                clip_off=kwargs['clip_off'],
                dither_off=kwargs['dither_off'],
                never_drop_input=kwargs['never_drop_input'],
                prime_output_buffers_using_stream_callback=kwargs[
                    'prime_output_buffers_using_stream_callback'
                ],
                sounddevice_defaults=_sounddevice_defaults(sd),
                resolved_device_info=_sounddevice_device_info(sd, kwargs['device']),
            )
            stream = sd.OutputStream(callback=self.callback, **kwargs)
            instrument('audio stream created', **_stream_info(stream))
            return stream
        except sd.PortAudioError as error:
            instrument('audio stream create error', error=str(error))
            self.diagnostics.record_stream_error(str(error))
            raise

    def submit(self, command: NotePress | Configure | PlaySpeech | StopAll) -> bool:
        return self.submit_batch([command])

    def submit_batch(
        self, commands: Sequence[NotePress | Configure | PlaySpeech | StopAll]
    ) -> bool:
        prepared: list[PreparedNote | Configure | PlaySpeech | StopAll] = []
        voice_maker = self.voice_maker
        for command in commands:
            trace('audio command submit', command=type(command).__name__)
            if isinstance(command, Configure):
                voice_maker = command.voice_maker
                prepared.append(command)
            elif isinstance(command, NotePress):
                voice = voice_maker(command.note_number) if command.is_press else None
                if voice is not None:
                    # Prepare the cached definition on the submitting thread.
                    _ = voice.definition
                prepared.append(PreparedNote(note=command, voice=voice))
            else:
                prepared.append(command)
        with self._command_lock:
            queue = self.commands
            if len(queue) + len(prepared) > MAX_AUDIO_COMMANDS:
                if any(
                    isinstance(c, PreparedNote) and c.note.is_press for c in prepared
                ):
                    return False
                for command in prepared:
                    while len(queue) >= MAX_AUDIO_COMMANDS:
                        for index, queued in enumerate(queue):
                            if (
                                isinstance(queued, PreparedNote)
                                and queued.note.is_press
                            ):
                                del queue[index]
                                break
                        else:
                            self._discard_commands()
                            queue.append(StopAll(finish_speech=True))
                            if isinstance(command, (StopAll, PreparedNote)):
                                break
                    if (
                        isinstance(command, StopAll)
                        and len(queue) >= MAX_AUDIO_COMMANDS
                    ):
                        self._discard_commands()
                    queue.append(command)
            else:
                queue.extend(prepared)
            self.__dict__['voice_maker'] = voice_maker
        return True

    def process_notifications(self) -> None:
        if (recorder := self.recorder) is not None:
            if recorder.error is not None and not recorder.error_reported:
                recorder.error_reported = True
                self.diagnostics.record_callback_error(
                    f'Recording failed: {recorder.error}'
                )
        increased = False
        while True:
            try:
                failed, message = self.notifications.get_nowait()
            except Empty:
                break
            if failed:
                instrument('audio callback error', error=message)
                self.diagnostics.record_callback_error(message)
            else:
                if 'underflow' in message.lower():
                    if not increased and self.increase_buffer_size is not None:
                        self.buffer_size = self.increase_buffer_size()
                        increased = True
                    message = f'{message}; buffer_size={self.buffer_size}'
                    if (stream := self.__dict__.get('stream')) is not None:
                        message += (
                            f'; active_blocksize={getattr(stream, "blocksize", None)}'
                        )
                instrument('audio callback status', status=message)
                self.diagnostics.record_callback_status(message)
        if increased and (stream := self.__dict__.get('stream')) is not None:
            if getattr(stream, 'blocksize', None) != self.buffer_size:
                restart = stream.active
                stream.stop()
                stream.close()
                self.__dict__.pop('stream')
                if restart:
                    from sounddevice import PortAudioError

                    try:
                        self.start()
                    except PortAudioError:
                        self.playback_complete.set()

    def start(self) -> None:
        self.process_notifications()
        self.playback_complete.clear()
        if 'stream' in self.__dict__ and self.stream.active:
            return
        try:
            instrument('audio stream start', **_stream_info(self.stream))
            self.last_callback_at = monotonic()
            self.stream.start()
            instrument('audio stream started', **_stream_info(self.stream))
        except Exception as error:
            if error.__class__.__name__ == 'PortAudioError':
                if stream := self.__dict__.pop('stream', None):
                    instrument('audio stream start error', error=str(error))
                    self.diagnostics.record_stream_error(str(error))
                    stream.close()
            raise

    def close(self) -> None:
        instrument('audio engine close')
        if stream := self.__dict__.pop('stream', None):
            stream.stop()
            stream.close()
        self.process_notifications()
        with self._command_lock:
            self._discard_commands()
        self.mixer.pressed_notes.clear()
        self.mixer.voices.clear()
        self.stop_when_silent = False

    def reconfigure(self) -> None:
        restart = 'stream' in self.__dict__ and self.stream.active
        instrument('audio engine reconfigure', restart=restart)
        self.close()
        if restart:
            self.start()

    def callback_stalled(self) -> bool:
        return monotonic() - self.last_callback_at > AUDIO_CALLBACK_STALL_SECONDS

    def wait(self, timeout: float | None = None) -> None:
        timed_out = False
        if (stream := self.__dict__.get('stream')) is not None:
            if stream.active:
                instrument('audio stream wait', timeout=timeout)
                interrupted = False
                try:
                    if timeout is None:
                        while not self.playback_complete.wait(
                            AUDIO_CALLBACK_POLL_SECONDS
                        ):
                            if self.callback_stalled():
                                timed_out = True
                                break
                    else:
                        timed_out = not self.playback_complete.wait(timeout)
                    if timed_out:
                        instrument('audio stream wait timeout')
                except KeyboardInterrupt:
                    interrupted = True
                    raise
                finally:
                    if timed_out or interrupted:
                        stream.abort()
                    else:
                        stream.stop()
                instrument('audio stream stopped after wait')
        self.process_notifications()
        if timeout is None and (
            failures := self.diagnostics.playback_report().failures
        ):
            raise RuntimeError(failures[0].detail)
        if timed_out:
            raise TimeoutError('Audio playback did not finish; audio may be incomplete')

    def callback(
        self, out: np.ndarray, frame_size: int, time: object, status: object
    ) -> None:
        completed = False
        reported = False
        try:
            if status:
                self.notifications.put((False, str(status)))
            self._drain_commands()
            if not self.mixer.voices and self.speech is None and self.recorder is None:
                self.mixer.frame_count += frame_size
                out.fill(128 if out.dtype == np.uint8 else 0)
            else:
                self._render_block(out, frame_size)
            self.last_callback_at = monotonic()
            if self.stop_when_silent and not self.mixer.voices and self.speech is None:
                self.playback_complete.set()
            completed = True
        except (ArithmeticError, RuntimeError, TypeError, ValueError) as error:
            from sounddevice import CallbackAbort

            self.notifications.put((True, str(error)))
            reported = True
            raise CallbackAbort from error
        finally:
            if not completed:
                self.playback_complete.set()
                if not reported and (error := sys.exception()) is not None:
                    self.notifications.put((True, f'{type(error).__name__}: {error}'))

    def _render_block(self, out: np.ndarray, frame_size: int) -> None:
        mixed = self.mixer.render(frame_size, float, out.shape[1])
        if self.speech is not None:
            mixed += self.speech.render(frame_size, float, out.shape[1])
            if self.speech.complete:
                self.speech = None
        if self.master_gain != 1:
            mixed *= self.master_gain
        if (recorder := self.recorder) is not None:
            recorder.write(mixed)
        if out.dtype.kind in 'iu':
            limits = np.iinfo(out.dtype)
            midpoint = 1 << (limits.bits - 1)
            mixed *= midpoint
            np.rint(mixed, out=mixed)
            if out.dtype.kind == 'u':
                mixed += midpoint
            np.clip(mixed, limits.min, limits.max, out=mixed)
        out[:] = mixed

    def _discard_commands(self) -> None:
        for command in self.commands:
            if isinstance(command, PlaySpeech):
                command.speech.error = 'Speech was discarded before playback'
        self.commands.clear()

    def _drain_commands(self) -> None:
        for _ in range(COMMANDS_PER_CALLBACK):
            with self._command_lock:
                if not self.commands:
                    return
                command = self.commands.popleft()

            if isinstance(command, PreparedNote):
                self.stop_when_silent = False
                self.mixer.apply(command.note, command.voice)
            elif isinstance(command, Configure):
                self.mixer.voice_maker = command.voice_maker
                self.mixer.polyphony = command.polyphony
                self.mixer.synchronize_oscillators = command.synchronize_oscillators
            elif isinstance(command, PlaySpeech):
                if self.speech is not None and self.speech is not command.speech:
                    self.speech.error = 'Speech was replaced during playback'
                self.speech = command.speech
            else:
                self.stop_when_silent = True
                if not command.finish_speech:
                    if self.speech is not None:
                        self.speech.error = 'Speech was stopped'
                    self.speech = None
                self.mixer.stop_all()


def _stream_info(stream: Stream) -> dict[str, object]:
    return {
        'active': stream.active,
        'samplerate': stream.samplerate,
        'channels': stream.channels,
        'blocksize': getattr(stream, 'blocksize', None),
        'latency': getattr(stream, 'latency', None),
        'dtype': _display_value(getattr(stream, 'dtype', None)),
        'device': getattr(stream, 'device', None),
        'closed': getattr(stream, 'closed', None),
    }


def _display_value(value: object) -> object:
    return str(value) if value is not None else None


def _sounddevice_defaults(sd: object) -> object:
    return getattr(sd, 'default', None)


def _sounddevice_device_info(sd: object, device: int | str | None) -> object:
    if device is None:
        return None
    if not callable(query_devices := getattr(sd, 'query_devices', None)):
        return None
    port_audio_error = getattr(sd, 'PortAudioError', None)
    errors = (OSError, RuntimeError, TypeError, ValueError)
    if isinstance(port_audio_error, type) and issubclass(
        port_audio_error, BaseException
    ):
        errors = (*errors, port_audio_error)
    try:
        return query_devices(device)
    except errors as error:
        return f'{type(error).__name__}: {error}'
