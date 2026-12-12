from __future__ import annotations

from functools import cached_property
from pathlib import Path
from shutil import disk_usage
from tempfile import TemporaryDirectory, TemporaryFile
from typing import BinaryIO, Protocol

import numpy as np
from numpy.typing import DTypeLike
from pydantic import BaseModel, ConfigDict, Field
from reccy.configuration.units import Seconds

from ..app.platform_info import report_error

BASE_SPEECH_RATE = 200
PHRASE_PUNCTUATION = '.:;!?'
SPEECH_BLOCK_FRAMES = 8192


class SpeechRenderError(RuntimeError):
    pass


class SpeechSegment(BaseModel, frozen=True):
    start: int
    data: np.ndarray

    @property
    def end(self) -> int:
        return self.start + len(self.data)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class SpeechPlayback(BaseModel):
    segments: list[SpeechSegment]
    level: float
    error: str | None = None
    position: int = 0
    next_segment: int = 0
    active_segments: list[int] = Field(default_factory=list)

    @cached_property
    def total_frames(self) -> int:
        return max((s.end for s in self.segments), default=0)

    @property
    def complete(self) -> bool:
        return self.position >= self.total_frames

    def render(self, frame_size: int, dtype: DTypeLike, channels: int) -> np.ndarray:
        end = self.position + frame_size
        out = np.zeros((frame_size, channels), dtype=np.float64)
        while (
            self.next_segment < len(self.segments)
            and self.segments[self.next_segment].start < end
        ):
            self.active_segments.append(self.next_segment)
            self.next_segment += 1
        remaining = []
        for index in self.active_segments:
            segment = self.segments[index]
            if segment.end <= self.position:
                continue
            start = max(self.position, segment.start)
            finish = min(end, segment.end)
            data = segment.data[start - segment.start : finish - segment.start]
            if data.shape[1] not in (1, channels):
                data = data.mean(axis=1, keepdims=True)
            out[start - self.position : finish - self.position] += data
            if segment.end > end:
                remaining.append(index)
        self.active_segments = remaining
        self.position = end
        if self.level != 1:
            out *= self.level
        return out.astype(dtype, copy=False)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class SpeechPhrase(BaseModel, frozen=True):
    text: str
    start: Seconds


class SpeechRequest(BaseModel, frozen=True):
    phrases: list[SpeechPhrase]
    sample_rate: int
    level: float
    speed: float
    voice: str | None


def render_speech(
    request: SpeechRequest,
) -> SpeechPlayback | None:
    if not request.phrases:
        return None
    offsets: dict[str, tuple[int, int, int]] = {}
    with (
        TemporaryDirectory(prefix='tuney-speech-') as directory,
        TemporaryFile() as output,
    ):
        for index, phrase in enumerate(request.phrases):
            if phrase.text in offsets:
                continue
            path = Path(directory) / f'phrase-{index}.wav'
            speech_file = _render_speech(
                phrase.text, BASE_SPEECH_RATE, path, request.voice
            )
            if speech_file is None or speech_file.frames == 0:
                raise SpeechRenderError(
                    f'Speech engine produced no audio for phrase {index + 1}: '
                    f'{phrase.text[:80]!r}'
                )
            offset = output.tell()
            _resample_file(speech_file, output, request.sample_rate, request.speed)
            offsets[phrase.text] = offset, output.tell(), speech_file.channels
            path.unlink()
        # Map only after every write succeeds. Segment views own the one mapping.
        output.flush()
        data = np.memmap(output, mode='r', dtype=np.uint8)
    segments = []
    for phrase in sorted(request.phrases, key=lambda p: p.start):
        start = round(phrase.start * request.sample_rate)
        offset, end, channels = offsets[phrase.text]
        samples = data[offset:end].view(np.float64).reshape(-1, channels)
        segments.append(SpeechSegment(start=start, data=samples))
    return SpeechPlayback(segments=segments, level=request.level)


class _SpeechFile(BaseModel):
    path: Path
    sample_rate: int
    frames: int
    channels: int


class _SpeechEngine(Protocol):
    def getProperty(self, name: str) -> list[object]: ...

    def setProperty(self, name: str, value: object) -> None: ...


def voice_names() -> list[str]:
    import pyttsx3

    try:
        engine = pyttsx3.init()
        voices = engine.getProperty('voices')
    except (OSError, RuntimeError) as error:
        report_error(f'Could not list speech voices: {error}')
        return []
    return sorted(
        str(name)
        for voice in voices
        if (name := getattr(voice, 'name', None)) is not None
    )


def _render_speech(
    text: str, rate: int, path: Path, voice: str | None
) -> _SpeechFile | None:
    import pyttsx3
    import soundfile

    engine = pyttsx3.init()
    engine.setProperty('rate', rate)
    if voice is not None:
        _set_voice(engine, voice)
    engine.save_to_file(text, str(path))
    engine.runAndWait()
    if not path.exists():
        return None
    info = soundfile.info(path)
    return _SpeechFile(
        path=path,
        sample_rate=info.samplerate,
        frames=info.frames,
        channels=info.channels,
    )


def _set_voice(engine: _SpeechEngine, name: str) -> None:
    for voice in engine.getProperty('voices'):
        voice_id = getattr(voice, 'id', None)
        if getattr(voice, 'name', None) == name or voice_id == name:
            engine.setProperty('voice', voice_id)
            return


def _resample_file(
    speech_file: _SpeechFile, output: BinaryIO, sample_rate: int, speed: float
) -> None:
    import soundfile

    scaled_frames = max(1, round(speech_file.frames / speed))
    frames = max(1, round(scaled_frames * sample_rate / speech_file.sample_rate))
    required = frames * speech_file.channels * np.dtype(np.float64).itemsize
    if required > disk_usage(speech_file.path.parent).free:
        raise SpeechRenderError('Insufficient temporary disk space for speech')
    source_step = (speech_file.frames - 1) / max(1, frames - 1)
    block_size = max(
        1, min(SPEECH_BLOCK_FRAMES, round(SPEECH_BLOCK_FRAMES / max(1, source_step)))
    )
    with soundfile.SoundFile(speech_file.path) as source:
        if frames == speech_file.frames:
            for samples in source.blocks(blocksize=SPEECH_BLOCK_FRAMES, always_2d=True):
                output.write(memoryview(samples).cast('B'))
            return
        for start in range(0, frames, block_size):
            end = min(frames, start + block_size)
            positions = np.arange(start, end) * source_step
            source_start = int(positions[0])
            source_end = min(speech_file.frames, int(np.ceil(positions[-1])) + 1)
            source.seek(source_start)
            samples = source.read(source_end - source_start, always_2d=True)
            source_positions = np.arange(source_start, source_start + len(samples))
            block = np.empty((end - start, speech_file.channels))
            for channel in range(speech_file.channels):
                block[:, channel] = np.interp(
                    positions, source_positions, samples[:, channel]
                )
            output.write(memoryview(block).cast('B'))
