"""DIT-288: the toolbar/Settings folder button opens the configured TPRC folder."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


def test_dit288_open_import_dir(tmp_path, monkeypatch):
    """The handler creates a missing folder and hands exactly it to Explorer."""
    import main

    opened = []
    # os.startfile only exists on Windows (the app target); raising=False keeps
    # the test collectable on a Linux dev box, where the handler reports an
    # error instead of crashing - that path is not what this test checks.
    monkeypatch.setattr(main.os, 'startfile', opened.append, raising=False)

    folder = tmp_path / 'TRIOS' / 'Methods'       # deliberately does not exist
    monkeypatch.setitem(main.backend.config, 'trios_import_dir', str(folder))

    assert main.open_trios_import_dir() is True
    assert folder.is_dir(), 'missing folder must be created before opening'
    assert opened == [str(folder)], 'Explorer must get exactly the configured folder'
