"""Pytest config for NiceGUI user fixture."""
import os
import tempfile
from pathlib import Path

# Keep tests in browser mode (no native window) — inherited by the app subprocess.
os.environ['TGA_NATIVE'] = '0'

# Every test run gets its own config directory. Without this the operator roster
# and the sign-in session written by test_backend.py leaked into test_ui.py: the
# app then opened already signed in, the gate never appeared, and the test failed
# in the suite while passing on its own. backend.py reads TGA_CONFIG_DIR.
_TEST_HOME = Path(tempfile.mkdtemp(prefix='tga_pytest_'))
os.environ['TGA_CONFIG_DIR'] = str(_TEST_HOME)
os.environ['HOME'] = str(_TEST_HOME)

pytest_plugins = ['nicegui.testing.user_plugin']
