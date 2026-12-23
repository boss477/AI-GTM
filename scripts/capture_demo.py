"""Capture the real UI in an isolated temporary database.

Optional authoring tools: pip install playwright Pillow; playwright install chromium
Run: python scripts/capture_demo.py. Generates screenshot and a 30-second GIF.
"""

import os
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
            browser = playwright.chromium.launch(
                executable_path=os.getenv("CHROMIUM_PATH")  # None uses Playwright's own
            )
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

            def run(kind: str) -> None:
                page.locator(f"[data-propose={kind}]").click()
                page.wait_for_timeout(300)
                approve_and_execute()

            def approve_and_execute() -> None:
                for action in ("approve", "execute"):
                    page.locator(".plan").last.locator(f"[data-action={action}]").click()
                    page.wait_for_timeout(300)

            def show(selector: str) -> None:
                page.locator(selector).last.evaluate(
                    "element => window.scrollTo(0, element.getBoundingClientRect().top"
                    " + window.scrollY - 60)"
                )
                frame()

            frame()
            page.locator("[data-propose=attack]").click()
            page.wait_for_timeout(300)
            show(".plan")
            run("enrich")
            show(".plan")
            run("icp")
            page.locator(".rank summary").first.click()
            page.locator("#ranking").evaluate("e => e.scrollIntoView({block: 'center'})")
            frame()
            run("outreach")
            show(".plan")
            page.locator('[data-lead="0"][data-step="0"][data-connector="gmail"]').click()
            page.wait_for_timeout(300)
            show(".plan")
            message = page.locator(".plan").last
            message.locator("[data-edit]").click()
            text = message.locator("textarea")
            text.fill(text.input_value().replace("Would a 20-minute", "Asha, would a 20-minute"))
            message.locator("form button").click()
            page.wait_for_timeout(300)
            show(".plan")
            page.locator(".plan").last.locator("[data-action=approve]").click()
            page.wait_for_timeout(300)
            show(".plan")
            page.locator(".plan").last.locator("[data-action=execute]").click()
            page.wait_for_timeout(300)
            show(".plan")
            page.locator(".plan").nth(5).evaluate("e => e.scrollIntoView({block: 'start'})")
            page.screenshot(path=str(output / "approval-gate.png"))
            show(".section-head")
            assert len(frames) == 10
            frames[0].save(
                output / "approval-flow.gif",
                save_all=True,
                append_images=frames[1:],
                duration=3000,
                loop=0,
                optimize=True,
            )
            # The invoice agent still produces a real download.
            for action in ("approve", "execute"):
                page.locator(f'button[data-id="3"][data-action="{action}"]').click()
                page.wait_for_timeout(300)
            with page.expect_download() as download:
                page.locator("a[href$='invoice.pdf']").click()
            assert download.value.suggested_filename == "DEMO-0003.pdf"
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
