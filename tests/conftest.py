"""Keep one Qt application alive across all widget test modules."""
import os
os.environ["EXIAOR_TELEMETRY"] = "0"
os.environ["EXIAOR_UPDATE_CHECK"] = "0"
# Unit tests must never discover the operator’s editor windows.
os.environ["EXIAOR_CLI_OFFLINE"] = "1"

import pytest


@pytest.fixture(autouse=True)
def isolate_board_workspace_preferences(request, monkeypatch):
    if 'qapp' in request.fixturenames:
        from PySide6.QtCore import QSettings
        from exiaor_eda_mcp import desktop_board_studio
        folder = request.getfixturevalue('tmp_path')
        preferences = QSettings(str(folder / 'board-workspace.ini'), QSettings.Format.IniFormat)
        monkeypatch.setattr(desktop_board_studio, 'QSettings', lambda *_: preferences)

@pytest.fixture(scope='session')
def qapp():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QCoreApplication, QEvent
    application = QApplication.instance() or QApplication([])
    yield application
    application.closeAllWindows()
    for widget in application.topLevelWidgets():
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    application.processEvents()
