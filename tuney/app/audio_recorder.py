from __future__ import annotations

import tempfile
import uuid
from collections.abc import Callable
from errno import EXDEV
from pathlib import Path
from shutil import copyfile

from pydantic import BaseModel, PrivateAttr
from reccy.runtime.files import atomic_output

from ..audio.player import Player
from ..ui.state import Action, State, StateChange
from .platform_info import instrument


class AudioRecorder(BaseModel):
    path: Path | None = None
    _closing: Player | None = PrivateAttr(None)
    comment: Callable[[], str] | None = None

    def on_transport_state(
        self,
        change: StateChange,
        player: Player,
        comment_factory: Callable[[], Callable[[], str]],
        path: Path | None = None,
    ) -> bool:
        instrument(
            'audio recorder transport',
            old_state=change.old_state,
            state=change.state,
            action=change.action,
        )
        if change.action == Action.save:
            if path is None:
                return False
            if change.old_state == State.recording:
                self.stop(player)
            self.save(path)
        elif change.action == Action.clear:
            if change.old_state == State.recording:
                self.stop(player)
            self.clear()
        elif change.action == Action.stop:
            if change.old_state == State.recording:
                self.stop(player)
        elif change.state == State.paused:
            self.stop(player)
        else:
            self.start(player, comment_factory)
        return True

    def start(
        self, player: Player, comment_factory: Callable[[], Callable[[], str]]
    ) -> None:
        instrument('audio recorder start', has_path=self.path is not None)
        self._finish_close()
        is_new = self.path is None
        path = self.path or Path(tempfile.gettempdir()) / f'tuney-{uuid.uuid4()}.wav'
        comment = comment_factory() if is_new else self.comment
        if is_new:
            path.touch(mode=0o600, exist_ok=False)
        started = False
        try:
            player.start_recording(path, comment, append=not is_new)
            started = True
        finally:
            if is_new and not started:
                path.unlink(missing_ok=True)
        self.path = path
        self.comment = comment

    def stop(self, player: Player) -> None:
        instrument('audio recorder stop')
        self._closing = player
        self._finish_close()

    def _finish_close(self) -> None:
        if self._closing is not None:
            self._closing.stop_recording()
            self._closing = None

    def save(self, path: Path) -> None:
        instrument('audio recorder save', path=path)
        self._finish_close()
        if self.path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.path.replace(path)
        except OSError as error:
            if error.errno != EXDEV:
                raise
            with atomic_output(path) as output:
                copyfile(self.path, output)
            self.path.unlink()
        self._forget()

    def clear(self) -> None:
        instrument('audio recorder clear')
        self._finish_close()
        if self.path is not None:
            self.path.unlink(missing_ok=True)
        self._forget()

    def _forget(self) -> None:
        self.path = None
        self.comment = None
