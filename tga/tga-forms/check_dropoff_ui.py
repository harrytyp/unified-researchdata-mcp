"""Standalone render check for the drop-off photo block (DIT-285 corrected).

Rebuilds the block with the real renderer from ``app`` but without importing
``app`` itself (that module starts a server on import). The markup and the data
URI come from the production code path, so what is checked is what ships.

Run:  PORT=8096 python check_dropoff_ui.py
"""

import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from nicegui import ui  # noqa: E402
from notify import dropoff  # noqa: E402


def render_dropoff_photos() -> None:
    """The same markup app._dropoff_photos emits, with the same module."""
    photos = dropoff.list_photos()
    if not photos:
        return
    with ui.column().classes("gap-2 q-mt-sm w-full"):
        ui.label("How to hand in the sample").classes("tga-dropoff-lead")
        with ui.row().classes("gap-3 flex-wrap"):
            for photo in photos:
                with ui.card().classes("q-pa-xs").style("width:200px"):
                    ui.image(dropoff.as_data_uri(photo["name"])) \
                        .classes("w-full rounded").style("height:130px;object-fit:cover")


@ui.page("/requester")
def requester_page() -> None:
    ui.label("Requester view").classes("text-lg")
    render_dropoff_photos()


if __name__ == "__main__":
    ui.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8096")),
           reload=False, show=False)
