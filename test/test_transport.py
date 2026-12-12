import pytest
from PySide6.QtWidgets import QMessageBox, QWidget

from test.app_helpers import ensure_qt_app
from tuney.ui.state import Action, State, StateChange
from tuney.ui.transport import Transport, _record_state


@pytest.mark.parametrize(
    ('state', 'expected'),
    [
        (State.ready, State.recording),
        (State.recording, State.paused),
        (State.paused, State.recording),
    ],
)
def test_record_button_changes_transport_state(state: State, expected: State) -> None:
    assert _record_state(state) == expected


def test_exit_cancel_and_failed_save_keep_take_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_qt_app()
    parent = QWidget()
    choices = iter(
        [
            QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
            QMessageBox.StandardButton.Discard,
        ]
    )
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: next(choices))
    errors: list[str] = []
    monkeypatch.setattr(QMessageBox, 'critical', lambda *args: errors.append(args[-1]))

    def handle(change: StateChange) -> bool:
        if change.action == Action.save:
            raise OSError('disk full')
        return True

    transport = Transport(parent, handle, lambda: 1.0)
    transport.record.click()
    assert not transport.confirm_close()
    assert transport.state == State.recording
    assert not transport.confirm_close()
    assert errors == ['disk full']
    assert transport.state == State.paused
    assert transport.confirm_close()
    assert transport.state == State.ready


def test_stop_button_pauses_without_saving() -> None:
    changes: list[tuple[State, Action]] = []
    transport = type(
        'FakeTransport',
        (),
        {'_set_state': lambda self, state, action: changes.append((state, action))},
    )()

    Transport._on_stop(transport)

    assert changes == [(State.paused, Action.stop)]
