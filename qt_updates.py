"""Background release checks and a localized, opt-in installation dialog."""
from __future__ import annotations

from queue import Empty, SimpleQueue
from threading import Thread

from PySide6.QtCore import QObject, QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
    QProgressBar, QVBoxLayout,
)

from app_info import VERSION
from qt_hud_widgets import HudButton
from update_client import RELEASES_URL, check_for_update, release_notes
from update_install import prepare_update, windows_build


def _check(results):
    # No Qt objects on this thread. An offline check must never hold up exit.
    try:
        results.put(check_for_update(VERSION))
    except Exception as error:
        results.put(error)


class UpdateController(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.pending = None
        self.dialog = None
        self.results = SimpleQueue()
        self.poll = QTimer(self)
        self.poll.setInterval(120)
        self.poll.timeout.connect(self._receive)

    def check(self, automatic=False):
        if getattr(self.window.core, 'demo_mode', False):
            return
        if automatic and not self.window.auto_check.isChecked():
            return
        if self.dialog is not None or self.pending is not None:
            return
        if self.poll.isActive():
            if not automatic:
                self.automatic = False
            return
        self.automatic = automatic
        self.poll.start()
        self.refresh_button()
        Thread(target=_check, args=(self.results,), daemon=True).start()

    def refresh_button(self):
        t = self.window.msg
        busy = self.poll.isActive()
        button = self.window.update_button
        button.setEnabled(not busy)
        button.setText(t('Проверка обновлений…', 'Checking for updates…') if busy else
                       t('Проверить обновления', 'Check for updates') + f'  ·  v{VERSION}')

    def _receive(self):
        window = self.window
        if (QApplication.activeModalWidget() or window._scan_busy or not window.isVisible()
                or window.initial_load_timer.isActive()):
            return
        try:
            result = self.results.get_nowait()
        except Empty:
            return
        self.poll.stop()
        self.refresh_button()
        t = window.msg
        if self.automatic and not window.auto_check.isChecked():
            return
        if isinstance(result, Exception):
            if not self.automatic:
                QMessageBox.warning(window, t('Обновления', 'Updates'), t(
                    'Не удалось проверить обновления на GitHub. Проверьте подключение и повторите попытку.',
                    'Could not check GitHub for updates. Check your connection and try again.'))
        elif result is None:
            if not self.automatic:
                window.show_toast(f'Установлена актуальная версия {VERSION}', f'Version {VERSION} is up to date')
        else:
            self.dialog = UpdateDialog(window, result)
            self.dialog.finished.connect(self._finished)
            self.dialog.open()

    def _finished(self, _result):
        dialog = self.dialog
        self.dialog = None
        self.pending = dialog.prepared
        dialog.deleteLater()
        if self.pending is not None and not self.window.close():
            self.pending.discard()
            self.pending = None


class _Download(QThread):
    progress = Signal(int, int)

    def __init__(self, dialog):
        super().__init__(dialog)
        self.release = dialog.release
        self.prepared = None
        self.error = None

    def run(self):
        try:
            self.prepared = prepare_update(self.release, self.progress.emit, self.isInterruptionRequested)
        except Exception as error:
            self.error = error


class UpdateDialog(QDialog):
    def __init__(self, window, release):
        super().__init__(window)
        self.editor = window
        self.release = release
        self.prepared = None
        self.worker = None
        self.cancelled = False
        t = window.msg
        self.setWindowTitle(t('Обновление редактора', 'Editor update'))
        self.setObjectName('updateDialog')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(window.styleSheet())
        self.setMinimumSize(520, 360)
        self.resize(670, 512)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 21, 24, 18)
        layout.setSpacing(12)
        heading = QLabel(t(f'Доступна версия {release.version}', f'Version {release.version} is available'))
        heading.setObjectName('reviewHeading')
        layout.addWidget(heading)
        size = release.size / (1024 * 1024)
        layout.addWidget(QLabel(t(f'Установлена {VERSION}   ·   Windows x64   ·   {size:.1f} МБ',
                                  f'Installed {VERSION}   ·   Windows x64   ·   {size:.1f} MB')))
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setAccessibleName(t('Что изменилось', 'What’s new'))
        self.notes.setPlainText(release_notes(release.notes, window.language) or
                                t('Описание обновления отсутствует.', 'No release notes were provided.'))
        layout.addWidget(self.notes, 1)
        self.progress = QProgressBar()
        self.progress.setObjectName('setupProgress')
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.later = HudButton(t('Позже', 'Later'))
        self.later.setFixedSize(134, 46)
        self.later.clicked.connect(self.reject)
        self.later.setDefault(True)
        buttons.addWidget(self.later)
        self.install = HudButton()
        self.install.setProperty('role', 'primary')
        self.install.setFixedSize(256, 46)
        self.install.setAutoDefault(False)
        self.install.clicked.connect(self._start)
        buttons.addWidget(self.install)
        layout.addLayout(buttons)
        if windows_build():
            self.install.setText(t('Обновить и перезапустить', 'Update and restart'))
            self.status.setText(t('Редактор скачает обновление с GitHub и проверит SHA-256 перед установкой.',
                                  'The editor will download the update from GitHub and verify its SHA-256 before installing.'))
            self.install.setEnabled(self._can_restart())
        else:
            self.install.setText(t('Открыть релиз на GitHub', 'View release on GitHub'))
            self.status.setText(t('Установка из редактора доступна в Windows EXE.',
                                  'In-app installation is available in the Windows EXE.'))

    def _can_restart(self):
        window = self.editor
        if window.has_pending_quantity() or (window.core.save and window.core.save.changed):
            self.status.setText(window.msg(
                'Есть несохранённые правки. Завершите редактирование и повторите проверку в «Инструментах».',
                'You have unsaved edits. Finish editing, then check for updates again in Tools.'))
            return False
        if window._scan_busy:
            self.status.setText(window.msg('Дождитесь окончания сканирования.', 'Wait for the game scan to finish.'))
            return False
        return True

    def _start(self):
        if not windows_build():
            QDesktopServices.openUrl(QUrl(f'{RELEASES_URL}/tag/v{self.release.version}'))
            self.reject()
            return
        if self.worker or not self._can_restart():
            return
        t = self.editor.msg
        self.cancelled = False
        self.install.setEnabled(False)
        self.later.setText(t('Отмена', 'Cancel'))
        self.status.setText(t('Загрузка обновления…', 'Downloading update…'))
        self.progress.setValue(0)
        self.progress.show()
        self.worker = _Download(self)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._complete)
        self.worker.start()

    def _progress(self, received, total):
        if self.cancelled:
            return
        percent = received * 100 // total
        self.progress.setValue(percent)
        t = self.editor.msg
        self.status.setText(t('Проверка архива и запуск самопроверки…', 'Verifying the ZIP and testing the new build…')
                            if received == total else t(f'Загрузка обновления… {percent}%', f'Downloading update… {percent}%'))

    def reject(self):
        if self.worker is None:
            super().reject()
            return
        self.cancelled = True
        self.worker.requestInterruption()
        self.later.setEnabled(False)
        self.status.setText(self.editor.msg('Отмена загрузки…', 'Cancelling download…'))

    def _complete(self):
        worker = self.worker
        self.worker = None
        worker.deleteLater()
        if self.cancelled:
            if worker.prepared:
                worker.prepared.discard()
            self.reject()
            return
        if worker.prepared:
            if self._can_restart():
                self.prepared = worker.prepared
                self.accept()
            else:
                worker.prepared.discard()
                self.install.setEnabled(False)
        else:
            t = self.editor.msg
            self.progress.hide()
            self.install.setEnabled(True)
            self.later.setText(t('Позже', 'Later'))
            self.status.setText(t(
                'Не удалось установить обновление. Проверьте интернет и права записи в папку редактора. Можно повторить попытку.',
                'Update failed. Check your connection and write access to the editor folder, then try again.'))
