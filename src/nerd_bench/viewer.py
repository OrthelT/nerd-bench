"""Collect website evidence in fresh, sandboxed Chromium sessions."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

from playwright.sync_api import Error, Page, sync_playwright

VIEWPORTS = {"desktop": (1366, 900), "phone": (390, 844)}
LOCAL_URL = "https://submission.invalid/index.html"


def _inspect(page: Page, local: bool) -> dict:
    frames = []
    for frame in page.frames[:8]:
        try:
            frames.append(
                frame.evaluate("""() => ({
                title: document.title,
                width: innerWidth, contentWidth: document.documentElement.scrollWidth,
                text: (document.body?.innerText || '').slice(0, 16000),
                brokenImages: [...document.images].filter(i => !i.naturalWidth).length,
                links: document.links.length
            })""")
            )
        except Error:
            frames.append({"error": "frame unavailable"})
    controls = page.locator("button, summary, select, input, [role=button]")
    count = controls.count()
    trials = []
    # Only exercise offline controls. Never submit a form on a hosted site.
    if local:
        for i in range(min(count, 5)):
            control = controls.nth(i)
            try:
                label = control.evaluate(
                    "e => (e.innerText || e.ariaLabel || e.id || e.type || e.tagName).slice(0,100)",
                    timeout=700,
                )
                before = page.content()
                if control.evaluate("e => e.tagName", timeout=700) == "SELECT":
                    control.select_option(index=1, timeout=800)
                else:
                    control.click(timeout=800)
                page.wait_for_timeout(150)
                trials.append({"label": label, "DOM_changed": before != page.content()})
            except Error:
                trials.append({"index": i, "error": "could not exercise control"})
    return {"frames": frames, "controls": count, "trials": trials}


def review_site(directory: Path, *, html: str | None = None, url: str | None = None) -> dict:
    """Render the standalone document without granting file access or loading dependencies."""
    directory.mkdir(parents=True, exist_ok=True)
    report = {}
    executable = os.getenv("NERD_BENCH_CHROMIUM") or shutil.which("chromium")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=executable, chromium_sandbox=True)
            for name, (width, height) in VIEWPORTS.items():
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    service_workers="block",
                    accept_downloads=False,
                    offline=html is not None,
                )
                errors = []
                if html is not None:

                    def serve(route):
                        if route.request.url == LOCAL_URL and route.request.is_navigation_request():
                            route.fulfill(content_type="text/html; charset=utf-8", body=html)
                        else:
                            if len(errors) < 10:
                                errors.append("Offline request blocked: " + route.request.resource_type)
                            route.abort()

                    context.route("**/*", serve)
                    context.route_web_socket("**/*", lambda socket: socket.close())
                page = context.new_page()
                page.set_default_timeout(8000)
                page.on("pageerror", lambda exc: errors.append(str(exc)[:250]))
                response = page.goto(
                    LOCAL_URL if html is not None else url, wait_until="domcontentloaded", timeout=20000
                )
                page.wait_for_timeout(600 if html is not None else 3000)
                page.screenshot(path=directory / f"{name}.png", animations="disabled")
                report[name] = _inspect(page, html is not None)
                report[name]["errors"] = errors[:10]
                report[name]["http_status"] = response.status if response else None
                context.close()
            browser.close()
    except Error as exc:
        raise RuntimeError(
            "Viewer failed. Check Chromium (uv run playwright install chromium) "
            "and site access. " + str(exc).splitlines()[0]
        ) from exc
    (directory / "review.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
