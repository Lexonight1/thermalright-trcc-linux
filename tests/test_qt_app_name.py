"""#349: the tray names the app "TRCC Linux", not ``__main__.py``.

On a StatusNotifierItem desktop (KDE, AppIndicator) Qt sends
``QCoreApplication.applicationName()`` as the tray item's Title and Id.  Left
unset, Qt takes argv[0]'s file name, and autostart and the desktop entry launch
``python -m trcc gui`` -- so argv[0] is ``.../trcc/__main__.py``.  The check
runs in a fresh process with that argv[0]: this one already has a Qt app
(pytest-qt), whose name was settled when it was built.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"

#: Build the QApplication as ``build_qt_app`` does, from the argv a
#: ``python -m trcc gui`` launch gives it, and report the name Qt holds.
_PROBE = f"""
import sys
sys.argv = [{str(_SRC / "trcc" / "__main__.py")!r}, "gui"]
from PySide6.QtWidgets import QApplication
from trcc.ui.qapp import configure_qapplication
qapp = QApplication(sys.argv)
before = qapp.applicationName()
configure_qapplication(qapp)
print(before)
print(qapp.applicationName())
"""


def test_tray_name_is_trcc_linux_under_python_m_trcc() -> None:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
           "PYTHONPATH": str(_SRC)}
    result = subprocess.run(
        [sys.executable, "-c", _PROBE], env=env, capture_output=True,
        text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr
    before, after = result.stdout.splitlines()[-2:]
    # The probe reproduces the report: unset, Qt names us after the script.
    assert before == "__main__.py"
    assert after == "TRCC Linux"
