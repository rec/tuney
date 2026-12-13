from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import TypeAdapter, ValidationError
from PySide6.QtCore import QFile, QMimeData, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox
from reccy.runtime.files import atomic_output

from ..app.platform_info import instrument
from ..presets.preset import delete_presets, preset_names, write_preset
from ..time.char_press import CharPress
from ..time.sequencer import is_sorted
from . import main_menu
from .export_dialog import ExportDialog
from .preset_dialogs import preset_name, selected_preset_names, test_sheet_preset_names

if TYPE_CHECKING:
    from .main_window import MainWindow

CHAR_PRESSES_MIME = 'application/x-tuney-char-presses+json'


def on_open_text_file(main_window: MainWindow, *_: object) -> None:
    instrument('ui open text file')
    main_window._is_saving = True
    try:
        result = main_window._get_open_file_name(
            main_menu.OPEN_TEXT_FILE_COMMAND,
            main_menu.OPEN_TEXT_FILE_COMMAND,
            'Text (*.txt);;All files (*)',
        )
        if filename := result[0]:
            try:
                main_window.app.load_text_file(Path(filename))
            except (OSError, ValueError) as error:
                QMessageBox.critical(main_window, 'Open Text File', str(error))
    finally:
        main_window._is_saving = False
        main_window._has_focus = False


def on_save(main_window: MainWindow, *_: object) -> None:
    instrument('ui save')
    main_window._is_saving = True
    try:
        result = main_window._get_save_file_name(
            main_menu.SAVE_COMMAND,
            main_menu.SAVE_COMMAND,
            'TOML (*.toml);;JSON (*.json)',
        )
        if filename := result[0]:
            try:
                main_window.app.save(Path(filename))
            except (OSError, ValueError) as error:
                QMessageBox.critical(main_window, 'Save', str(error))
    finally:
        main_window._is_saving = False
        main_window._has_focus = False


def on_save_as_audio(main_window: MainWindow, *_: object) -> None:
    instrument('ui save as audio')
    _save_export(main_window, main_menu.SAVE_AS_AUDIO_COMMAND)


def on_save_test_sheet(main_window: MainWindow, *_: object) -> None:
    instrument('ui save test sheet')
    if not (presets := test_sheet_preset_names(main_window)):
        return
    _save_export(main_window, main_menu.SAVE_TEST_SHEET_COMMAND, presets)


def _save_export(
    main_window: MainWindow, title: str, presets: list[str] | None = None
) -> None:
    if main_window.export_dialog is not None:
        return
    main_window._is_saving = True
    try:
        result = main_window._get_save_file_name(
            title,
            title,
            'WAV (*.wav);;All files (*)',
        )
        if filename := result[0]:
            try:
                ExportDialog(main_window, Path(filename), title, presets)
            except (OSError, RuntimeError, ValueError) as error:
                QMessageBox.critical(main_window, title, str(error))
    finally:
        main_window._is_saving = main_window.export_dialog is not None
        main_window._has_focus = False


def on_save_preset(main_window: MainWindow, *_: object) -> None:
    instrument('ui save preset')
    if (name := preset_name(main_window)) is None:
        return
    if (
        name in preset_names()
        and QMessageBox.question(
            main_window,
            'Save preset',
            f'Use the current settings in place of preset "{name}"?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        != QMessageBox.StandardButton.Yes
    ):
        return
    try:
        with main_window.history.preset_edit([name]):
            write_preset(name, main_window.app.dump_data())
    except (OSError, ValueError) as error:
        QMessageBox.critical(main_window, 'Save preset', str(error))
        return
    main_window.ui.rebuild_control_panel()


def on_delete_presets(main_window: MainWindow, *_: object) -> None:
    instrument('ui delete presets')
    if not (names := selected_preset_names(main_window)):
        return
    try:
        with main_window.history.preset_edit(names):
            delete_presets(names)
    except (OSError, ValueError) as error:
        QMessageBox.critical(main_window, 'Delete presets', str(error))
        return
    main_window.ui.rebuild_control_panel()


def on_open_config_folder(main_window: MainWindow, *_: object) -> None:
    instrument('ui open config folder')
    path = config_path(main_window)
    folder = path.expanduser().parent.resolve()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        QMessageBox.critical(
            main_window,
            'Open enclosing folder for config file',
            f'Could not create {folder}:\n\n{error}',
        )
        return
    if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
        QMessageBox.critical(
            main_window,
            'Open enclosing folder for config file',
            f'Could not open {folder}',
        )


def on_trash_config_file(main_window: MainWindow, *_: object) -> None:
    instrument('ui trash config file')
    path = config_path(main_window).expanduser().resolve()
    if not path.exists():
        QMessageBox.critical(
            main_window,
            'Put Config file in Trash',
            f'Config file does not exist:\n\n{path}',
        )
        return
    moved, _trash_path = QFile.moveToTrash(str(path))
    if not moved:
        QMessageBox.critical(
            main_window,
            'Put Config file in Trash',
            f'Could not put config file in Trash:\n\n{path}',
        )


def config_path(main_window: MainWindow) -> Path:
    return main_window.app.config_file or main_window.app._autosave.path


def on_copy_from_state(main_window: MainWindow, *_: object) -> None:
    instrument('ui copy from state')
    main_window.qt_app.clipboard().setText(main_window.app.dump_toml())


def on_paste_into_state(main_window: MainWindow, *_: object) -> None:
    instrument('ui paste into state')
    try:
        main_window.app.restore_text(
            main_window.qt_app.clipboard().text(), main_window.history.checkpoint_undo
        )
    except (ValueError, ValidationError) as error:
        QMessageBox.critical(main_window, 'Paste into state', str(error))
        return
    main_window.ui.rebuild_control_panel()
    main_window.ui.rebuild_note_grid()
    main_window.sync_config_actions()
    main_window.update_text_display()


def on_copy_text(main_window: MainWindow, *_: object) -> None:
    instrument('ui copy text')
    mime = QMimeData()
    mime.setText(main_window.app.display_text)
    mime.setData(
        CHAR_PRESSES_MIME,
        json.dumps([c.model_dump() for c in main_window.app.char_presses]).encode(),
    )
    main_window.qt_app.clipboard().setMimeData(mime)


def on_paste_text(main_window: MainWindow, *_: object) -> None:
    instrument('ui paste text')
    clipboard = main_window.qt_app.clipboard()
    mime = clipboard.mimeData()
    if mime is not None and mime.hasFormat(CHAR_PRESSES_MIME):
        try:
            presses = is_sorted(
                TypeAdapter(list[CharPress]).validate_json(
                    bytes(mime.data(CHAR_PRESSES_MIME).data())
                )
            )
        except (ValidationError, ValueError) as error:
            QMessageBox.critical(main_window, 'Paste text', str(error))
            return
    else:
        if not (text := clipboard.text()):
            return
        presses = list(main_window.app.text_timings.char_presses(text))
    with main_window.history.text_edit():
        main_window.app.__dict__['char_presses'] = presses
        main_window.app.key_recorder.clear()
    main_window.update_text_display()


def on_load_autosave(main_window: MainWindow, checked: bool) -> None:
    instrument('ui load autosave', checked=checked)
    if checked == main_window.app.load_autosave:
        return
    main_window.history.checkpoint_undo()
    main_window.app.load_autosave = checked


def on_swap_with_autosave(main_window: MainWindow, *_: object) -> None:
    instrument('ui swap with autosave')
    path = main_window.app._autosave.path
    try:
        data, loop, geometry, problem = main_window.app._autosave.read_session()
        if problem is not None:
            raise problem
        type(main_window.app).model_validate(data)
    except (OSError, ValueError, ValidationError) as error:
        QMessageBox.critical(main_window, 'Swap with autosave', str(error))
        return
    try:
        main_window.history.checkpoint_undo()
        with atomic_output(path) as staged:
            main_window.app.save_autosave(staged)
            main_window.app.restore_data(data)
            if loop is not None:
                main_window.history.loop_state = loop
                main_window.ui.refresh_loop_controls()
                main_window.ui.set_loop_state(loop.replay)
                main_window.ui.set_randomize_on_each_loop_state(
                    loop.randomize_on_each_loop
                )
            if geometry is not None:
                main_window.app.__dict__['_autosave_window_state'] = geometry
                main_window._restore_window_state()
            main_window.sync_config_actions()
            main_window.ui.rebuild_control_panel()
            main_window.ui.rebuild_note_grid()
            main_window.update_text_display()
    except (OSError, ValueError, ValidationError) as error:
        QMessageBox.critical(main_window, 'Swap with autosave', str(error))
        return
