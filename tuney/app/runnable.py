from abc import ABC, abstractmethod
from collections.abc import Callable
from threading import Thread

from reccy.runtime import logging

LOGGER = logging.get_logger(__name__)


def start_thread(target: Callable[[], object], daemon: bool = True) -> Thread:
    """Start a thread and return it"""

    def catch_target() -> None:
        try:
            target()
        except Exception as error:
            LOGGER.exception('%s', error)

    t = Thread(target=catch_target, daemon=daemon)
    t.start()
    return t


class Runnable(ABC):
    def run(self) -> None:
        self._begin()
        self._run_started()

    def _begin(self) -> None:
        self._running = True

    def _run_started(self) -> None:
        try:
            if self._running:
                self._run()
        finally:
            self.stop()

    @abstractmethod
    def _run(self) -> None: ...

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> Thread:
        self._begin()
        return start_thread(self._run_started)

    def stop(self) -> None:
        self._running = False

    _running: bool = False


class Loop(Runnable):
    def _run_started(self) -> None:
        try:
            while self._running:
                self._run()
        finally:
            self.stop()
