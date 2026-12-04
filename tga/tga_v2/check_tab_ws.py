"""Times a tab click end to end, split by WebSocket frame.

The 1.6 s from click to a visible panel can be in one of three places:
  - the click never leaves the browser (no frame sent)
  - the frame is sent, the server is slow (long gap before the reply)
  - the reply arrives fast and the browser paints slowly

Playwright exposes every WebSocket frame with a timestamp, so this separates
them instead of guessing.

Run:  python check_tab_ws.py http://127.0.0.1:8112
"""

import json
import os
import sys
import time

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8112").rstrip("/")
CONFIG = os.environ.get("TGA_CONFIG_DIR", "")

if CONFIG:
    path = os.path.join(CONFIG, ".tga_nomad_config.json")
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    data["nomad_pat"] = "nomad_pat_" + "x" * 43
    data["operator_account"] = {"name": "Martin Schramm",
                                "since": "2026-12-01T12:00:00"}
    data["debug_mode"] = True
    os.makedirs(CONFIG, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)

frames = []

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()

    def on_ws(ws):
        print(f"websocket opened: {ws.url[:60]}")
        ws.on("framesent", lambda p: frames.append(("sent", time.perf_counter(), p)))
        ws.on("framereceived", lambda p: frames.append(("recv", time.perf_counter(), p)))

    page.on("websocket", on_ws)
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_timeout(6000)

    cards = page.evaluate("document.querySelectorAll('.tga-card').length")
    gate = page.evaluate("document.body.innerText.includes('Who is at the instrument')")
    print(f"cards={cards} gate={gate}")
    if gate:
        print("ABORT")
        browser.close()
        sys.exit(2)

    for target in ("settings", "list", "settings"):
        frames.clear()
        page.wait_for_timeout(300)

        click_at = time.perf_counter()
        page.evaluate("""(name) => {
          const tab = Array.from(document.querySelectorAll('.q-tab'))
            .find(t => (t.innerText || '').toLowerCase().includes(name));
          tab.click();
        }""", target)

        # When did the tab itself look active (pure CSS, no server)?
        active_at = None
        appeared_at = None
        deadline = time.time() + 12
        while time.time() < deadline:
            state = page.evaluate("""() => {
              const active = Array.from(document.querySelectorAll('.q-tab'))
                .find(t => t.classList.contains('q-tab--active'));
              const panel = document.querySelector('.q-tab-panel');
              return {
                active: active ? (active.innerText || '').split('\\n').pop() : '',
                text: (panel ? panel.innerText : '').slice(0, 40),
              };
            }""")
            if active_at is None and target in state["active"].lower():
                active_at = time.perf_counter()
            if appeared_at is None and state["text"].strip():
                if target in ("settings",) and "Appearance" in state["text"]:
                    appeared_at = time.perf_counter()
                    break
                if target == "list" and "Board" not in state["text"]:
                    appeared_at = time.perf_counter()
                    break
            page.wait_for_timeout(25)

        sent = [t for kind, t, _ in frames if kind == "sent"]
        recv = [t for kind, t, _ in frames if kind == "recv"]

        print(f"\n--- click -> {target}")
        print(f"  tab looks active : "
              f"{(active_at - click_at) * 1000 if active_at else float('nan'):8.0f} ms")
        print(f"  panel has content: "
              f"{(appeared_at - click_at) * 1000 if appeared_at else float('nan'):8.0f} ms")
        print(f"  ws frames sent   : {len(sent)}  first at "
              f"{(sent[0] - click_at) * 1000:8.0f} ms" if sent else "  ws frames sent   : 0")
        if sent and recv:
            after = [t for t in recv if t >= sent[0]]
            if after:
                print(f"  first reply      : {(after[0] - sent[0]) * 1000:8.0f} ms "
                      f"after the request left")
            print(f"  replies total    : {len(recv)}")

    browser.close()
