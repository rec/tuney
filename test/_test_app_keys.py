import os
import signal
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QKeyEvent, QKeySequence
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTextEdit, QWidget

from tuney.app.app import App
from tuney.app.export_job import ExportUpdate
from tuney.app.global_config import GlobalConfig
from tuney.mapper.mapper import Mapper
from tuney.presets import preset
from tuney.scale.ratios import Ratios
from tuney.scale.table import Table
from tuney.scale.tuning import Computed, Tuning, TuningSource
from tuney.time.char_press import CharPress
from tuney.ui import (
    error_dialogs,
    export_dialog,
    file_commands,
    file_dialogs,
    key_events,
    layout,
    main_window,
    preset_dialogs,
    startup,
)
from tuney.ui.history import History
from tuney.ui.main_window import SIGNAL_POLL_IN_MS, MainWindow


def run(names: list[str]) -> None:
    _qt_app = QApplication.instance() or QApplication([])
    for name in names:
        globals()[name]()


def test_export_progress_cancel_and_shutdown() -> None:
    qt_app = QApplication.instance() or QApplication([])

    class Window(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.app = App(text='a')
            self.qt_app = qt_app
            self.export_dialog = None
            self._is_saving = False
            self._has_focus = False

    class Job:
        def __init__(self, *args: object) -> None:
            self.update = ExportUpdate(percent=25, message='Rendering audio')
            self.cancelled = False
            self.finished = False

        def poll(self) -> bool:
            return self.finished

        def cancel(self) -> None:
            self.cancelled = True

        def close(self) -> None:
            self.cancelled = True
            self.finished = True

    old_job = export_dialog.ExportJob
    export_dialog.ExportJob = Job
    try:
        window = Window()
        dialog = export_dialog.ExportDialog(window, Path('unused.wav'), 'Export')
        assert window._is_saving
        dialog.poll()
        assert dialog.value() == 25
        assert dialog.labelText() == 'Rendering audio'
        button = dialog.findChild(QPushButton)
        assert button is not None
        button.click()
        assert dialog.job.cancelled
        dialog.job.finished = True
        dialog.poll()
        assert window.export_dialog is None
        assert not window._is_saving
        assert not dialog.timer.isActive()
        second = export_dialog.ExportDialog(window, Path('unused.wav'), 'Export')
        second.shutdown()
        assert second.job.finished
        assert second.job.cancelled
        assert not second.timer.isActive()
        window.close()
    finally:
        export_dialog.ExportJob = old_job


def _shortcut_text(shortcuts: list[QKeySequence]) -> str:
    return ', '.join(
        i.toString(QKeySequence.SequenceFormat.PortableText) for i in shortcuts
    )


def test_qt_key_events() -> None:
    def key_event(
        key: Qt.Key,
        text: str = '',
        modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
        event_type: QKeyEvent.Type = QKeyEvent.Type.KeyPress,
    ) -> QKeyEvent:
        return QKeyEvent(event_type, key, modifiers, text)

    chars = []
    app = type('KeyApp', (), {})()
    app._key_chars = {}
    app.app = type('FakeApp', (), {'on_char': lambda self, c: chars.append(c)})()
    key_events.time.time = iter([100.0, 100.25, 100.5, 100.75, 101.0, 102.0]).__next__

    assert not MainWindow._on_key_event(app, key_event(Qt.Key.Key_CapsLock), True)
    assert not MainWindow._on_key_event(
        app, key_event(Qt.Key.Key_A, 'a', Qt.KeyboardModifier.MetaModifier), True
    )

    MainWindow._on_key_event(app, key_event(Qt.Key.Key_A, 'A'), True)
    MainWindow._on_key_event(
        app, key_event(Qt.Key.Key_A, event_type=QKeyEvent.Type.KeyRelease), False
    )
    MainWindow._on_key_event(app, key_event(Qt.Key.Key_Backspace), True)
    MainWindow._on_key_event(app, key_event(Qt.Key.Key_Return), True)
    MainWindow._on_key_event(app, key_event(Qt.Key.Key_C, 'c'), True)
    MainWindow._on_key_event(
        app,
        key_event(
            Qt.Key.Key_C,
            modifiers=Qt.KeyboardModifier.ControlModifier,
            event_type=QKeyEvent.Type.KeyRelease,
        ),
        False,
    )

    assert chars == [
        CharPress('A', time=100.0),
        CharPress('A', False, time=100.25),
        CharPress('\b', time=100.5),
        CharPress('\n', time=100.75),
        CharPress('c', time=101.0),
        CharPress('c', False, time=102.0),
    ]


def test_incremental_text_display() -> None:
    QApplication.instance() or QApplication([])
    textbox = QTextEdit()
    textbox.setPlainText('ab')
    ui = type(
        'TextUI',
        (),
        {'textbox': textbox, 'count_label': QLabel(), '_text_character_count': 2},
    )()

    layout.Layout.append_text(ui, 'c')
    layout.Layout.append_text(ui, '\nd')
    layout.Layout.append_text(ui, '😀')

    assert textbox.toPlainText() == 'abc\nd😀'
    assert ui.count_label.text() == 'Chars: 6'


def test_macos_option_composed_characters() -> None:
    chars = []
    app = type('KeyApp', (), {})()
    app._key_chars = {}
    app.app = type('FakeApp', (), {'on_char': lambda self, c: chars.append(c)})()
    key_events.time.time = iter([100.0, 100.25]).__next__
    platform = key_events.sys.platform
    key_events.sys.platform = 'darwin'

    try:
        assert MainWindow._on_key_event(
            app,
            QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_E,
                Qt.KeyboardModifier.AltModifier,
                'é',
            ),
            True,
        )
        assert MainWindow._on_key_event(
            app,
            QKeyEvent(
                QKeyEvent.Type.KeyRelease,
                Qt.Key.Key_E,
                Qt.KeyboardModifier.NoModifier,
            ),
            False,
        )
    finally:
        key_events.sys.platform = platform

    assert chars == [
        CharPress('é', time=100.0),
        CharPress('é', False, time=100.25),
    ]


def test_macos_option_special_keys_remain_ignored() -> None:
    chars = []
    app = type('KeyApp', (), {})()
    app._key_chars = {}
    app.app = type('FakeApp', (), {'on_char': lambda self, c: chars.append(c)})()
    platform = key_events.sys.platform
    key_events.sys.platform = 'darwin'

    try:
        assert not MainWindow._on_key_event(
            app,
            QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_Backspace,
                Qt.KeyboardModifier.AltModifier,
                '',
            ),
            True,
        )
    finally:
        key_events.sys.platform = platform

    assert chars == []


def test_non_macos_alt_characters_remain_ignored() -> None:
    chars = []
    app = type('KeyApp', (), {})()
    app._key_chars = {}
    app.app = type('FakeApp', (), {'on_char': lambda self, c: chars.append(c)})()
    platform = key_events.sys.platform
    key_events.sys.platform = 'linux'

    try:
        assert not MainWindow._on_key_event(
            app,
            QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_E,
                Qt.KeyboardModifier.AltModifier,
                'é',
            ),
            True,
        )
    finally:
        key_events.sys.platform = platform

    assert chars == []


def test_app_event_filter() -> None:
    def key_event(key: Qt.Key, text: str = '') -> QKeyEvent:
        return QKeyEvent(
            QKeyEvent.Type.KeyPress,
            key,
            Qt.KeyboardModifier.NoModifier,
            text,
        )

    chars = []
    app = type('KeyApp', (), {})()
    app._key_chars = {}
    app.focus_in_control_panel = False
    app.app = type('FakeApp', (), {'on_char': lambda self, c: chars.append(c)})()
    app._on_key_event = lambda event, is_press: MainWindow._on_key_event(
        app, event, is_press
    )
    key_events.time.time = lambda: 100.0

    assert MainWindow.eventFilter(app, app, key_event(Qt.Key.Key_A, 'a'))
    assert chars == [CharPress('a', time=100.0)]

    chars.clear()
    app.focus_in_control_panel = True
    assert not MainWindow.eventFilter(app, app, key_event(Qt.Key.Key_A, 'a'))
    assert chars == []


def test_app_mainloop_exits_on_sigint() -> None:
    calls = []
    handlers = []

    class Signal:
        def __init__(self) -> None:
            self.callback = None

        def connect(self, callback: object) -> None:
            self.callback = callback

    class FakeTimer:
        def __init__(self, parent: object) -> None:
            calls.append(('timer', parent))
            self.timeout = Signal()

        def start(self, delay: int) -> None:
            calls.append(('start', delay))

        def stop(self) -> None:
            calls.append('stop')

        def deleteLater(self) -> None:
            calls.append('delete')

    class FakeQtApp:
        def exec(self) -> None:
            handlers[-1][1](signal.SIGINT, None)
            calls.append('exec')

        def quit(self) -> None:
            calls.append('quit')

    old_timer = main_window.QTimer
    old_getsignal = main_window.signal.getsignal
    old_signal = main_window.signal.signal

    try:
        main_window.QTimer = FakeTimer
        main_window.signal.getsignal = lambda signum: 'old'
        main_window.signal.signal = lambda signum, handler: handlers.append(
            (signum, handler)
        )

        app = type(
            'LoopApp',
            (),
            {
                'qt_app': FakeQtApp(),
                'activate': lambda self: calls.append('activate'),
                'close': lambda self: calls.append('close'),
                '_on_sigint': lambda self, signum, frame: MainWindow._on_sigint(
                    self, signum, frame
                ),
            },
        )()

        MainWindow.mainloop(app)
    finally:
        main_window.QTimer = old_timer
        main_window.signal.getsignal = old_getsignal
        main_window.signal.signal = old_signal

    assert calls == [
        ('timer', app),
        ('start', SIGNAL_POLL_IN_MS),
        'activate',
        'close',
        'quit',
        'exec',
        'stop',
        'delete',
    ]
    assert handlers[0][0] == signal.SIGINT
    assert callable(handlers[0][1])
    assert handlers[-1] == (signal.SIGINT, 'old')


def test_application_uses_cross_platform_style() -> None:
    from PySide6.QtWidgets import QWidget

    class FakeControlPanel:
        show_advanced = True

        def show_mode(self, checked: bool) -> None:
            self.show_advanced = checked

        @staticmethod
        def save_state() -> None:
            pass

    class FakeTextItem:
        def __init__(self, text: str) -> None:
            self._text = text

        def text(self) -> str:
            return self._text

    class FakeTextTimings:
        def __init__(self) -> None:
            self.rows: list[list[str]] = []

        def rowCount(self) -> int:
            return len(self.rows)

        def item(self, row: int, column: int) -> FakeTextItem:
            return FakeTextItem(self.rows[row][column])

    class FakeWindowLayout(QWidget):
        def __init__(self, window: MainWindow) -> None:
            super().__init__(window)
            self.control_panel = FakeControlPanel()
            self.text_timings = FakeTextTimings()

        def set_text(self, _text: str) -> None:
            pass

        def set_text_timings(self, rows: list[list[str]]) -> None:
            self.text_timings.rows = rows

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'state.toml'
        startup.autosave_file = path
        old_layout = layout.Layout
        try:
            layout.Layout = FakeWindowLayout
            window = MainWindow(App(gui=True, silent=True))
        finally:
            layout.Layout = old_layout
        app = window.qt_app

        assert window.app.main_window is window
        assert app.applicationName() == 'Tuney'
        assert app.style().objectName().lower() == 'fusion'
        menu_actions: dict[str, list[str]] = {}
        action_shortcuts: dict[str, str] = {}
        for action in window.menuBar().actions():
            if (menu := action.menu()) is not None:
                menu_actions[action.text()] = [i.text() for i in menu.actions()]
                action_shortcuts |= {
                    i.text(): _shortcut_text(i.shortcuts()) for i in menu.actions()
                }
        edit_actions = menu_actions['Edit']
        file_actions = menu_actions['File']
        view_actions = menu_actions['View']
        help_actions = menu_actions['Help']
        version_label = f'Tuney {version("tuney")}'

        assert all(
            shortcut
            for text, shortcut in action_shortcuts.items()
            if text != version_label
        )
        help_shortcut = action_shortcuts.pop('Tuney Help')
        action_shortcuts.pop(version_label)
        assert help_shortcut in {'Ctrl+?, Help', 'F1, Help'}
        expected_shortcuts = {
            'Undo': 'Ctrl+Z',
            'Redo': 'Ctrl+Y',
            'Randomize Timing': 'Ctrl+R',
            'Randomize Settings': 'Ctrl+Alt+R',
            'Clear': 'Ctrl+B',
            'Clear Text': 'Ctrl+Alt+B',
            'Show Text Timings': 'Ctrl+T',
            'Dark Mode': 'Ctrl+Alt+D',
            'Advanced': 'Ctrl+Alt+A',
            'Open Text File': 'Ctrl+O',
            'Save preset...': 'Ctrl+P',
            'Delete presets...': 'Ctrl+Alt+P',
            'Import tuning...': 'Ctrl+I',
            'Export tuning...': 'Ctrl+E',
            'Save': 'Ctrl+S',
            'Save as Audio...': 'Ctrl+Alt+E',
            'Save Test Sheet...': 'Ctrl+Alt+Shift+E',
            'Open enclosing folder for config file': 'Ctrl+Alt+O',
            'Put Config file in Trash': 'Ctrl+Alt+Del',
            'Copy from state': 'Ctrl+Alt+C',
            'Paste into state': 'Ctrl+Alt+V',
            'Load autosave on start': 'Ctrl+L',
            'Swap with autosave': 'Ctrl+Alt+S',
            'Refresh Devices': 'Ctrl+D',
            'Show Log Location': 'Ctrl+Alt+L',
            'Report a problem...': 'Ctrl+Alt+I',
        }
        assert action_shortcuts == expected_shortcuts, action_shortcuts
        assert 'Save preset...' in file_actions
        assert 'Save as Audio...' in file_actions
        assert 'Save Test Sheet...' in file_actions
        assert 'Delete presets...' in file_actions
        assert 'Load autosave on start' in file_actions
        assert 'Swap with autosave' in file_actions
        assert 'Advanced' in view_actions
        assert 'Dark Mode' in view_actions
        assert 'Show Text Timings' in view_actions
        assert 'Randomize Settings' in edit_actions
        assert version_label in help_actions
        assert 'Clear' in edit_actions
        assert 'Clear Text' in edit_actions
        assert 'Clear' not in file_actions
        assert 'Clear Text' not in file_actions
        assert window.show_text_timings_action.isCheckable()
        assert not window.show_text_timings_action.isChecked()
        assert window.advanced_action.isCheckable()
        assert window.advanced_action.isChecked()

        window.app.text = [CharPress('a', time=0.0), CharPress('a', False, 25.0)]
        window.app.__dict__.pop('char_presses', None)
        window.show_text_timings_action.trigger()

        assert window.app.show_text_timings
        assert window.ui.text_timings.rowCount() == 1
        assert window.ui.text_timings.item(0, 0).text() == 'a'
        assert window.ui.text_timings.item(0, 1).text() == '0'
        assert window.ui.text_timings.item(0, 2).text() == '25'

        window.advanced_action.trigger()

        assert not window.ui.control_panel.show_advanced
        window.close()


def test_loop_state_restoration_does_not_retoggle_checkboxes() -> None:
    app = HistoryApp()

    app.history.loop_replay = False

    assert app.ui.loop.calls == []

    app.history.loop_replay = True

    assert app.ui.loop.calls == ['select']

    app.ui.loop.calls.clear()
    app.history.loop_replay = True

    assert app.ui.loop.calls == []


def test_app_activate_and_history() -> None:
    calls = []
    app = type(
        'ActivateApp',
        (),
        {
            'show': lambda self: calls.append('show'),
            'raise_': lambda self: calls.append('raise'),
            'activateWindow': lambda self: calls.append('activate'),
            'setFocus': lambda self: calls.append('focus'),
            '_apply_restored_window_state': lambda self: None,
            '_finish_activate': lambda self: None,
            '_has_focus': False,
        },
    )()

    MainWindow.activate(app)
    assert calls == ['show', 'raise', 'activate', 'focus']
    assert app._has_focus

    app = HistoryApp()
    app.history.checkpoint_undo()
    app.app.max_gap = 2.0
    app.history.loop_before = 0.5
    app.history.undo()

    assert app.app.max_gap == 1.0
    assert app.history.loop_before == 0.0

    app.history.redo()

    assert app.app.max_gap == 2.0
    assert app.history.loop_before == 0.5

    app.app.max_gap = 3.0
    app.app.mapper = Mapper(alphabet='abc')
    app.app.text = [CharPress('a', time=0.0)]
    app.app.__dict__.pop('char_presses', None)
    app.history.loop_replay = True
    app.history.loop_before = 0.25
    app.history.loop_after = 0.5
    app.history.loop_tempo = 2.0
    app.history.randomize_on_each_loop = True

    app.history.clear_settings()

    assert app.app.max_gap == App().max_gap
    assert app.app.mapper.alphabet is None
    assert app.app.char_presses == []
    assert not app.app.gui
    assert not app.history.loop_replay
    assert app.history.loop_before == 0.0
    assert app.history.loop_after == 0.0
    assert app.history.loop_tempo == 1.0
    assert not app.history.randomize_on_each_loop
    app.history.undo()

    assert app.app.max_gap == 3.0
    assert app.app.display_text == 'a'

    app = HistoryApp()
    app.app.__dict__['main_window'] = app
    app.app.gui = True
    app.app.max_gap = 3.0
    app.app.text = [CharPress('a', time=0.0)]
    app.app.__dict__.pop('char_presses', None)

    app.app.clear()

    data = App().model_dump()
    data['gui'] = True
    assert app.app.model_dump() == data
    assert app.app.char_presses == []
    assert app.ui.text == ''
    app.history.undo()

    assert app.app.max_gap == 3.0
    assert app.app.display_text == 'a'

    app.app.max_gap = 4.0
    MainWindow.on_clear_text(app)

    assert app.app.max_gap == 4.0
    assert app.app.char_presses == []
    assert app.ui.text == ''
    app.history.undo()

    assert app.app.max_gap == 4.0
    assert app.app.display_text == 'a'

    app.app.load_autosave = True
    MainWindow.on_load_autosave(app, False)

    assert not app.app.load_autosave
    app.history.undo()

    assert app.app.load_autosave

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'state.toml'
        startup.autosave_file = path
        app.app.__dict__.pop('_autosave', None)
        autosaved = App(gui=False, max_gap=2.0, load_autosave=False)
        autosaved._autosave.save(autosaved.save)
        app.app.max_gap = 3.0
        app.app.load_autosave = True

        MainWindow.on_swap_with_autosave(app)

        assert app.app.max_gap == 2.0
        assert not app.app.load_autosave
        assert App.model_validate(preset.read_file(path)).max_gap == 3.0
        app.history.undo()

        assert app.app.max_gap == 3.0
        assert app.app.load_autosave

    with tempfile.TemporaryDirectory() as tmp:
        os.environ['XDG_STATE_HOME'] = tmp
        messages = []

        class FakeMessageBox:
            @staticmethod
            def information(parent: object, title: str, text: str) -> None:
                messages.append((parent, title, text))

        old_message_box = error_dialogs.QtWidgets.QMessageBox
        try:
            error_dialogs.QtWidgets.QMessageBox = FakeMessageBox
            MainWindow.on_show_log(app)
        finally:
            error_dialogs.QtWidgets.QMessageBox = old_message_box

        assert messages == [
            (
                app,
                'Tuney log',
                f'Log file:\n\n{Path(tmp) / "tuney" / "tuney.log"}',
            )
        ]

    opened = []

    class FakeDesktopServices:
        @staticmethod
        def openUrl(url: QUrl) -> bool:
            opened.append(url.toLocalFile())
            return True

    file_commands.QDesktopServices = FakeDesktopServices

    with tempfile.TemporaryDirectory() as tmp:
        config_file = Path(tmp) / 'configs' / 'settings.toml'
        app.app.config_file = config_file
        MainWindow.on_open_config_folder(app)

        assert [Path(i).resolve() for i in opened] == [config_file.parent.resolve()]
        assert config_file.parent.is_dir()

    with tempfile.TemporaryDirectory() as tmp:
        opened.clear()
        autosave_file = Path(tmp) / 'state' / 'state.toml'
        app = HistoryApp()
        startup.autosave_file = autosave_file
        MainWindow.on_open_config_folder(app)

        assert [Path(i).resolve() for i in opened] == [autosave_file.parent.resolve()]
        assert autosave_file.parent.is_dir()

    trashed = []

    class FakeFile:
        moved = True

        @staticmethod
        def moveToTrash(path: str) -> tuple[bool, str]:
            trashed.append(path)
            return FakeFile.moved, ''

    file_commands.QFile = FakeFile

    with tempfile.TemporaryDirectory() as tmp:
        config_file = Path(tmp) / 'configs' / 'settings.toml'
        config_file.parent.mkdir()
        config_file.write_text('max_gap = 2.0\n')
        app = HistoryApp()
        app.app.config_file = config_file
        MainWindow.on_trash_config_file(app)

        assert [Path(i).resolve() for i in trashed] == [config_file.resolve()]

        FakeFile.moved = False
        with patch.object(file_commands.QMessageBox, 'critical') as critical:
            MainWindow.on_trash_config_file(app)
        critical.assert_called_once_with(
            app,
            'Put Config file in Trash',
            f'Could not put config file in Trash:\n\n{config_file.resolve()}',
        )
        FakeFile.moved = True

    with tempfile.TemporaryDirectory() as tmp:
        trashed.clear()
        autosave_file = Path(tmp) / 'state' / 'state.toml'
        autosave_file.parent.mkdir()
        autosave_file.write_text('max_gap = 2.0\n')
        app = HistoryApp()
        startup.autosave_file = autosave_file
        MainWindow.on_trash_config_file(app)

        assert [Path(i).resolve() for i in trashed] == [autosave_file.resolve()]


def test_app_reports_problem() -> None:
    opened: list[str] = []

    class FakeDesktopServices:
        @staticmethod
        def openUrl(url: QUrl) -> bool:
            opened.append(url.toString())
            return True

    error_dialogs.QDesktopServices = FakeDesktopServices
    error_dialogs.report_problem_options = lambda _: error_dialogs.ProblemReportOptions(
        include_log=False,
        include_snapshot=False,
    )
    app = HistoryApp()

    MainWindow.on_report_problem(app)

    assert opened
    assert opened[0].startswith('https://github.com/rec/tuney/issues/new?')
    assert 'Tuney+problem+report' in opened[0]
    assert 'TRACE' not in opened[0]


def test_app_imports_and_exports_tuning() -> None:
    app = HistoryApp()

    with tempfile.TemporaryDirectory() as tmp:
        app.app.__dict__['global_config'] = GlobalConfig(file=Path(tmp) / 'global.toml')
        path = Path(tmp) / 'input.scl'
        Ratios(text='2', name='input.scl', desc='one step').write_scala_file(path)

        class FakeOpenDialog:
            @staticmethod
            def getOpenFileName(*_: object) -> tuple[str, str]:
                return str(path), ''

        file_dialogs.QFileDialog = FakeOpenDialog

        MainWindow.on_import_tuning(app)

    assert app.history.undo_stack
    assert app.app.tuning.ratios == Ratios(text='2', name='input.scl', desc='one step')
    assert app.ui.rebuild_control_panel_count == 1

    with tempfile.TemporaryDirectory() as tmp:
        app.app.__dict__['global_config'] = GlobalConfig(file=Path(tmp) / 'global.toml')
        path = Path(tmp) / 'output.scl'

        class FakeSaveDialog:
            @staticmethod
            def getSaveFileName(*_: object) -> tuple[str, str]:
                return str(path), ''

        file_dialogs.QFileDialog = FakeSaveDialog

        MainWindow.on_export_tuning(app)

        assert Ratios.read_scala_file(path).ratios == [2]

    app = HistoryApp()
    app.app.tuning = app.app.tuning.model_copy(
        update={'type': TuningSource.computed, 'computed': Computed(octave_ratio=4)}
    )

    with tempfile.TemporaryDirectory() as tmp:
        app.app.__dict__['global_config'] = GlobalConfig(file=Path(tmp) / 'global.toml')
        path = Path(tmp) / 'computed.scl'

        class FakeComputedSaveDialog:
            @staticmethod
            def getSaveFileName(*_: object) -> tuple[str, str]:
                return str(path), ''

        file_dialogs.QFileDialog = FakeComputedSaveDialog

        MainWindow.on_export_tuning(app)

        assert (
            Ratios.read_scala_file(path).ratios
            == Computed(octave_ratio=4).as_ratios().ratios
        )

    class FakeAction:
        def __init__(self) -> None:
            self.enabled = True

        def setEnabled(self, enabled: bool) -> None:
            self.enabled = enabled

    app.export_tuning_action = FakeAction()
    app.app.tuning.type = None
    MainWindow._update_export_tuning_action(app)
    assert app.export_tuning_action.enabled

    app.app.tuning = app.app.tuning.model_copy(
        update={'type': TuningSource.table, 'table': Table(text='440')}
    )
    MainWindow._update_export_tuning_action(app)
    assert not app.export_tuning_action.enabled

    app.app.tuning = Tuning(
        type=TuningSource.table, table=None, computed=None, ratios=None
    )
    MainWindow._update_export_tuning_action(app)
    assert not app.export_tuning_action.enabled


def test_file_dialogs_remember_last_directories() -> None:
    app = HistoryApp()

    with tempfile.TemporaryDirectory() as tmp:
        first = Path(tmp) / 'first' / 'input.txt'
        second = Path(tmp) / 'second' / 'output.toml'
        calls: list[str] = []
        app.app.__dict__['global_config'] = GlobalConfig(file=Path(tmp) / 'global.toml')

        class FakeDialog:
            @staticmethod
            def getOpenFileName(*args: object) -> tuple[str, str]:
                calls.append(str(args[2]))
                return str(first), ''

            @staticmethod
            def getSaveFileName(*args: object) -> tuple[str, str]:
                calls.append(str(args[2]))
                return str(second), ''

        file_dialogs.QFileDialog = FakeDialog

        MainWindow._get_open_file_name(app, 'Open Text File', 'Open Text File', '*')
        MainWindow._get_save_file_name(app, 'Save', 'Save', '*')
        MainWindow._get_open_file_name(app, 'Open Text File', 'Open Text File', '*')
        MainWindow._get_save_file_name(app, 'Save', 'Save', '*')

    assert calls == ['', '', str(first.parent), str(second.parent)]


def test_app_saves_audio_from_current_text() -> None:
    app = HistoryApp()
    app.app.text = [
        CharPress('a', time=0),
        CharPress('a', False, 100),
    ]
    app.app.__dict__.pop('char_presses', None)
    rendered = []

    with tempfile.TemporaryDirectory() as tmp:
        app.app.__dict__['global_config'] = GlobalConfig(file=Path(tmp) / 'global.toml')
        path = Path(tmp) / 'out.wav'

        class FakeSaveDialog:
            @staticmethod
            def getSaveFileName(*_: object) -> tuple[str, str]:
                return str(path), ''

        file_dialogs.QFileDialog = FakeSaveDialog
        old_export_dialog = file_commands.ExportDialog
        try:
            file_commands.ExportDialog = lambda *args: rendered.append(args)
            MainWindow.on_save_as_audio(app)
        finally:
            file_commands.ExportDialog = old_export_dialog

    window, output, title, presets = rendered[0]
    assert window is app
    assert output == path
    assert title == file_commands.main_menu.SAVE_AS_AUDIO_COMMAND
    assert presets is None


def test_app_saves_test_sheet_from_current_text() -> None:
    app = HistoryApp()
    rendered = []
    old_preset_names = file_commands.test_sheet_preset_names
    old_export_dialog = file_commands.ExportDialog
    try:
        with tempfile.TemporaryDirectory() as tmp:
            app.app.__dict__['global_config'] = GlobalConfig(
                file=Path(tmp) / 'global.toml'
            )
            path = Path(tmp) / 'test-sheet.wav'

            class FakeSaveDialog:
                @staticmethod
                def getSaveFileName(*_: object) -> tuple[str, str]:
                    return str(path), ''

            file_dialogs.QFileDialog = FakeSaveDialog
            file_commands.test_sheet_preset_names = lambda _: [
                'first',
                'second',
            ]
            file_commands.ExportDialog = lambda *args: rendered.append(args)

            MainWindow.on_save_test_sheet(app)
    finally:
        file_commands.test_sheet_preset_names = old_preset_names
        file_commands.ExportDialog = old_export_dialog

    window, output, title, presets = rendered[0]
    assert output == path
    assert window is app
    assert presets == ['first', 'second']


def test_app_cancels_test_sheet_without_preset_selection() -> None:
    app = HistoryApp()
    calls = []
    old_preset_names = file_commands.test_sheet_preset_names
    old_export_dialog = file_commands.ExportDialog
    try:
        file_commands.test_sheet_preset_names = lambda _: []
        file_commands.ExportDialog = lambda *args: calls.append(args)

        MainWindow.on_save_test_sheet(app)
    finally:
        file_commands.test_sheet_preset_names = old_preset_names
        file_commands.ExportDialog = old_export_dialog

    assert calls == []


def test_app_saves_and_deletes_presets() -> None:
    app = HistoryApp()
    old_user_presets = preset.USER_PRESETS
    old_input_dialog = preset_dialogs.QtWidgets.QInputDialog
    old_selected_preset_names = file_commands.selected_preset_names
    try:
        with tempfile.TemporaryDirectory() as tmp:
            preset.USER_PRESETS = Path(tmp)

            class FakeInputDialog:
                @staticmethod
                def getText(*_: object) -> tuple[str, bool]:
                    return 'mine', True

            preset_dialogs.QtWidgets.QInputDialog = FakeInputDialog
            app.app.max_gap = 2.0

            MainWindow.on_save_preset(app)

            path = Path(tmp) / 'mine.toml'
            assert path.exists()
            assert preset.read_preset('mine')['max_gap'] == 2.0

            file_commands.selected_preset_names = lambda _: ['mine']

            MainWindow.on_delete_presets(app)

            assert not path.exists()

            app.history.undo()

            assert path.exists()

            app.history.redo()

            assert not path.exists()
    finally:
        preset.USER_PRESETS = old_user_presets
        preset_dialogs.QtWidgets.QInputDialog = old_input_dialog
        file_commands.selected_preset_names = old_selected_preset_names


def test_close_releases_audio_before_closing_player() -> None:
    calls: list[str] = []

    class ControlPanel:
        @staticmethod
        def save_state() -> None:
            calls.append('save_state')

    class UI:
        control_panel = ControlPanel()

    class Autosave:
        @staticmethod
        def save(callback: object) -> None:
            calls.append('autosave')

    class MidiListener:
        @staticmethod
        def close() -> None:
            calls.append('midi_close')

    class MidiOutput:
        @staticmethod
        def close() -> None:
            calls.append('midi_output_close')

    class Midi:
        output = MidiOutput()

    class Player:
        @staticmethod
        def stop_all() -> None:
            calls.append('stop_all')

        @staticmethod
        def wait(timeout: float | None = None) -> None:
            calls.append(('wait', timeout))

        @staticmethod
        def close() -> None:
            calls.append('close')

    class App:
        _autosave = Autosave()
        midi = Midi()
        midi_listener = MidiListener()
        player = Player()

        @staticmethod
        def save_autosave(_: object) -> None:
            pass

    window = type('Window', (), {'ui': UI(), 'app': App()})()

    MainWindow._close_app(window)

    assert calls == [
        'save_state',
        'autosave',
        'midi_close',
        'midi_output_close',
        'stop_all',
        ('wait', 2.0),
        'close',
    ]


class FakeLoop:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def select(self) -> None:
        self.calls.append('select')

    def deselect(self) -> None:
        self.calls.append('deselect')


class FakeAction:
    def __init__(self) -> None:
        self.checked = False

    def setChecked(self, checked: bool) -> None:
        self.checked = checked


class FakeLayout:
    def __init__(self) -> None:
        self.loop = FakeLoop()
        self.randomize_on_each_loop = FakeLoop()
        self.rebuild_control_panel_count = 0
        self.text = None
        self.text_timings = None

    def set_text(self, text: object) -> None:
        self.text = text

    def set_text_timings(self, rows: list[list[str]]) -> None:
        self.text_timings = rows

    def set_active_text_timing(self, index: int | None) -> None:
        pass

    def rebuild_control_panel(self) -> None:
        self.rebuild_control_panel_count += 1

    def rebuild_note_grid(self) -> None:
        pass

    def refresh_loop_controls(self) -> None:
        pass

    def set_loop_state(self, loop_replay: bool) -> None:
        if loop_replay:
            self.loop.select()
        else:
            self.loop.deselect()

    def set_randomize_on_each_loop_state(self, randomize_on_each_loop: bool) -> None:
        if randomize_on_each_loop:
            self.randomize_on_each_loop.select()
        else:
            self.randomize_on_each_loop.deselect()


class FakeGeometry:
    def __init__(self, x: int, y: int, width: int, height: int) -> None:
        self._x = x
        self._y = y
        self._width = width
        self._height = height

    def x(self) -> int:
        return self._x

    def y(self) -> int:
        return self._y

    def width(self) -> int:
        return self._width

    def height(self) -> int:
        return self._height


class HistoryApp:
    def __init__(self) -> None:
        self.export_dialog = None
        self.app = App(max_gap=1.0)
        self.ui = FakeLayout()
        self.history = History(self)
        self.load_autosave_action = FakeAction()
        self.dark_mode_action = FakeAction()
        self.show_text_timings_action = FakeAction()

    def update_text_display(self, added: str | None = None) -> None:
        if self.app.show_text_timings:
            self.ui.set_text_timings(self.app.display_text_timings)
        else:
            self.ui.set_text(self.app.display_text)

    def sync_config_actions(self) -> None:
        self.load_autosave_action.setChecked(self.app.load_autosave)
        self.show_text_timings_action.setChecked(self.app.show_text_timings)
        self.dark_mode_action.setChecked(False)

    @staticmethod
    def x() -> int:
        return 10

    @staticmethod
    def y() -> int:
        return 20

    @staticmethod
    def width() -> int:
        return 640

    @staticmethod
    def height() -> int:
        return 480

    @staticmethod
    def geometry() -> FakeGeometry:
        return FakeGeometry(x=10, y=20, width=640, height=480)

    @staticmethod
    def frameGeometry() -> FakeGeometry:
        return FakeGeometry(x=10, y=20, width=640, height=480)

    @staticmethod
    def normalGeometry() -> FakeGeometry:
        return FakeGeometry(x=10, y=20, width=640, height=480)

    @staticmethod
    def windowState() -> str:
        return 'window state'

    @staticmethod
    def isMaximized() -> bool:
        return False

    @staticmethod
    def isMinimized() -> bool:
        return False

    @staticmethod
    def isFullScreen() -> bool:
        return False

    def geometry_log_data(self) -> dict[str, object]:
        return MainWindow.geometry_log_data(self)

    def _set_tuning(self, tuning: object) -> None:
        MainWindow._set_tuning(self, tuning)

    def _get_open_file_name(
        self, caption: str, dialog_key: str, filter_: str
    ) -> tuple[str, str]:
        return MainWindow._get_open_file_name(self, caption, dialog_key, filter_)

    def _get_save_file_name(
        self, caption: str, dialog_key: str, filter_: str
    ) -> tuple[str, str]:
        return MainWindow._get_save_file_name(self, caption, dialog_key, filter_)

    def _config_path(self) -> Path:
        return MainWindow._config_path(self)


if __name__ == '__main__':
    run(sys.argv[1:])
