"""Use Night Shift in a real browser, at desktop and phone sizes. Not part of pytest.

    python tests/browser_check.py            # or add: site, live, wasm

It checks the replay site (a fresh build) and the live server (on temporary data):
a run, an approval, a rejection, a staged failure, and a crash with a resume.
Then it does the same with no server, with Python running inside the page.
"""
import functools
import http.server
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from itertools import product
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).parent.parent
SIZES = {"desktop": (1280, 1100), "phone": (390, 844), "small phone": (320, 640)}


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class Files(http.server.ThreadingHTTPServer):
    request_queue_size = 128            # the default of 5 refuses a browser's burst of requests


def watch(page):
    """Collect everything that would show up as an error in the browser's console."""
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    return errors


def fits(page, where):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{where} is wider than the screen"


def serve_site():
    """Build the site once and serve it from this process."""
    subprocess.run([sys.executable, "-m", "nightshift", "site"], cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    server = Files(("127.0.0.1", 0), functools.partial(Quiet, directory=ROOT / "site"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/"


def in_browser(browser):
    """The same project with no server: Python runs in the page. Needs the internet, to fetch Pyodide."""
    server, url = serve_site()
    for name in ("desktop", "phone"):
        width, height = SIZES[name]
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = watch(page)
        page.goto(url)
        page.get_by_role("button", name="Run it live here").click()
        expect(page.locator("#message")).to_contain_text("Ready", timeout=90_000)
        if name == "desktop":
            page.click("[data-id=payments-down]")
            page.get_by_role("button", name="Approve fix").wait_for(timeout=40_000)
            page.get_by_role("button", name="Check out").click()
            expect(page.locator("#visit")).to_contain_text("502")
            page.get_by_role("button", name="Approve fix").click()
            expect(page.locator("#decision")).to_contain_text("healthy again", timeout=20_000)
            page.get_by_role("button", name="Check out").click()
            expect(page.locator("#visit")).to_contain_text("Works")
            page.get_by_role("button", name="Replay this run").click()
            expect(page.locator("#run-note")).to_contain_text("Replayed")
            print("in the browser: broken, approved, repaired and replayed")
        page.select_option("#mishap", "misjudge")
        page.click("[data-id=broken-migration]")                # needs a real database lock
        expect(page.locator("#run-title")).to_have_text("Broken migration")
        page.get_by_role("button", name="Pull the plug").click(timeout=30_000)
        page.get_by_role("button", name="Resume").click(timeout=60_000)
        page.get_by_role("button", name="Approve fix").wait_for(timeout=40_000)
        expect(page.locator("#report")).to_contain_text("failed migration")
        expect(page.locator("#report")).to_contain_text("challenged the first diagnosis")
        fits(page, f"live in the browser, {name}")
        assert not errors, errors
        page.close()
        print(f"in the browser, {name}: killed mid-run and resumed, and the reviewer caught the staged mistake")
    server.shutdown()


def replay_site(browser):
    server, url = serve_site()
    for name, (width, height) in SIZES.items():
        page = browser.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
        errors = watch(page)
        page.goto(url)
        expect(page.locator("#report")).to_contain_text("Root cause")
        for kind, flow in product(("recorded-ai", "recorded"), ("team", "single")):
            page.select_option("#kind", kind)
            page.select_option("#flow", flow)
            for tile in page.locator("#tiles button").all():
                tile.click()
                expect(page.locator("#run-title")).to_have_text(tile.text_content())
                expect(page.locator("#report")).to_contain_text("Root cause")
                expect(page.locator("#run-note")).to_contain_text("Team" if flow == "team" else "One agent")
                expect(page.locator("#run-note")).to_contain_text("Its answer was" if kind == "recorded-ai" else "no AI")
                expect(page.locator("#decision button")).to_have_count(0)       # a replay must not offer approval
                fits(page, f"{name}: {tile.text_content()}")
        for mishap in page.locator("#mishap option").all()[1:]:
            page.select_option("#mishap", mishap.get_attribute("value"))
            expect(page.locator("#run-note")).to_contain_text("Staged failure")
            expect(page.locator("#report")).to_contain_text("Root cause")
        link = page.url
        page.goto("about:blank")
        page.goto(link)                                                         # a shared link opens the same run
        expect(page.locator("#run-note")).to_contain_text("Staged failure")
        if name != "small phone":
            page.goto(url)
            expect(page.locator("#report")).to_contain_text("Root cause")
            page.wait_for_timeout(300)
            page.screenshot(path=ROOT / "docs" / f"{name}.png", full_page=name == "phone")
        assert not errors, errors
        page.close()
        print(f"replay site, {name}: every recording opens, nothing overflows, no errors")
    server.shutdown()


def start_server(port, home):
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    process = subprocess.Popen([sys.executable, "-m", "nightshift", "serve", "--port", str(port)], cwd=ROOT, creationflags=flags,
                               env={**os.environ, "NIGHTSHIFT_DATA": home}, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://localhost:{port}/healthz", timeout=2)
            return process
        except OSError:
            time.sleep(0.2)
    raise AssertionError("the server did not start")


def live_server(browser):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    home = tempfile.mkdtemp(prefix="nightshift-")
    process = start_server(port, home)
    try:
        page = browser.new_page(viewport={"width": 1280, "height": 1100})
        errors = watch(page)
        page.goto(f"http://localhost:{port}/")
        decision = page.locator("#decision")

        page.click("[data-id=payments-down]")
        page.get_by_role("button", name="Approve fix").wait_for(timeout=20_000)
        page.get_by_role("button", name="Check out").click()
        expect(page.locator("#visit")).to_contain_text("502")
        page.get_by_role("button", name="Approve fix").click()
        expect(decision).to_contain_text("healthy again", timeout=15_000)
        page.get_by_role("button", name="Check out").click()
        expect(page.locator("#visit")).to_contain_text("Works")
        page.get_by_role("button", name="Replay this run").click()
        expect(page.locator("#transport")).to_be_visible()
        print("live: broken, approved, repaired and replayed")

        page.select_option("#mishap", "invent")
        page.click("[data-id=bad-deploy]")
        page.get_by_role("button", name="Reject").wait_for(timeout=20_000)
        page.locator("#chart .bar[aria-label^='Changes'][tabindex='0']").focus()
        page.keyboard.press("Enter")
        expect(page.locator("#detail")).to_contain_text("C99 does not exist")
        page.get_by_role("button", name="Reject").click()
        expect(decision).to_contain_text("Nothing was changed")
        assert not errors, errors
        print("live: invented evidence was sent back, and the fix was rejected")

        page.select_option("#mishap", "")
        page.click("[data-id=disk-full]")
        expect(page.locator("#run-title")).to_have_text("Disk full")
        page.locator("#chart .bar[aria-label^='Changes']").wait_for(timeout=15_000)
        process.kill()                                                          # a power cut, not a polite stop
        process.wait()
        expect(page.locator("#offline")).to_contain_text("Lost contact")
        process = start_server(port, home)
        page.get_by_role("button", name="Resume").click(timeout=20_000)
        page.get_by_role("button", name="Approve fix").wait_for(timeout=20_000)
        expect(page.locator("#chart")).to_contain_text("restarted")
        expect(page.locator("#offline")).to_be_hidden()
        page.close()
        print("live: the server was killed mid-run, and the run was resumed")
        began = time.time()
        process.send_signal(signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGINT)
        process.wait(10)
        print(f"live: Ctrl+C stopped the server in {time.time() - began:.1f} s")
    finally:
        process.kill()


if __name__ == "__main__":
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception:
            browser = p.chromium.launch(channel="msedge")
        for part in sys.argv[1:] or ["site", "live", "wasm"]:
            {"site": replay_site, "live": live_server, "wasm": in_browser}[part](browser)
        browser.close()
