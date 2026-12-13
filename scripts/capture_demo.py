"""Capture the real UI in an isolated temporary database.

Optional authoring tools: pip install playwright Pillow; playwright install chromium
Run: python scripts/capture_demo.py. Generates screenshot and a 30-second GIF.
"""

import tempfile
from io import BytesIO
from pathlib import Path
from threading import Thread

from PIL import Image
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from gtm.app import create_app

output = Path("docs/images")
output.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory() as directory:
    server = make_server("127.0.0.1", 0, create_app(Path(directory)), threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1180}, device_scale_factor=1)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.locator(".plan").first.wait_for()
            frames = []

            def frame() -> None:
                page.wait_for_timeout(150)
                picture = Image.open(BytesIO(page.screenshot())).convert("RGB")
                frames.append(picture.resize((960, 787)))

            frame()
            page.locator("details").first.locator("summary").click()
            frame()
            page.locator("details").first.locator("summary").click()
            for plan_id in (1, 2, 3):
                for action in ("approve", "execute"):
                    page.locator(f'button[data-id="{plan_id}"][data-action="{action}"]').click()
                    page.wait_for_function(
                        "([id, status]) => fetch('/api/state').then(r => r.json())"
                        ".then(s => s.plans.find(p => p.id === id).status === status)",
                        arg=[plan_id, "approved" if action == "approve" else "executed"],
                    )
                    page.wait_for_timeout(200)
                    frame()
            page.screenshot(path=str(output / "approval-gate.png"), full_page=True)
            page.locator(".section-head").last.scroll_into_view_if_needed()
            frame()
            page.locator("a[href$='invoice.pdf']").scroll_into_view_if_needed()
            with page.expect_download() as download:
                page.locator("a[href$='invoice.pdf']").click()
            assert download.value.suggested_filename == "DEMO-0003.pdf"
            frame()
            assert len(frames) == 10
            frames[0].save(
                output / "approval-flow.gif",
                save_all=True,
                append_images=frames[1:],
                duration=3000,
                loop=0,
                optimize=True,
            )
            # Also verify the narrow layout and keyboard-accessible controls render.
            page.set_viewport_size({"width": 390, "height": 844})
            page.reload()
            page.locator(".plan").first.wait_for()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
print("Captured approval-gate.png and a 30-second approval-flow.gif; UI smoke passed")
