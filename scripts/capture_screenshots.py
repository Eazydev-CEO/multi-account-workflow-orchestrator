"""Capture interface screenshots from the running application.

    python scripts/capture_screenshots.py [--base-url http://localhost:8100]

Signs in as the seeded demo user, visits each documented page in both themes at
a fixed 1440x1000 viewport, and writes PNGs to docs/screenshots/. Also reports
any browser console errors it sees, so a broken page fails the capture rather
than producing a broken screenshot.

Prerequisites: the stack is running and `manage.py seed_demo` has been run.
Session state is kept in memory only and never written to disk.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "docs" / "screenshots"

VIEWPORT = {"width": 1440, "height": 1000}
DEVICE_SCALE_FACTOR = 1

DEMO_EMAIL = "owner@northstar.example.com"

PAGES = [
    ("dashboard", "/dashboard/"),
    ("workflows", "/workflows/"),
    ("workflow-runs", "/runs/"),
    ("accounts", "/accounts/"),
]
THEMES = ("dark", "light")

# Console noise that is not an application defect.
IGNORED_CONSOLE = (
    "favicon",
    "Download the React DevTools",
)


def sign_in(page, base_url: str, password: str) -> None:
    page.goto(f"{base_url}/auth/login/", wait_until="networkidle")
    page.fill('input[name="email"]', DEMO_EMAIL)
    page.fill('input[name="password"]', password)
    page.click('button[type="submit"]')
    page.wait_for_url(f"{base_url}/dashboard/", timeout=15_000)


def settle(page) -> None:
    """Wait until the page is genuinely finished rendering."""
    page.wait_for_load_state("networkidle")
    page.evaluate("() => document.fonts ? document.fonts.ready : true")
    # Charts animate for ~260ms; spinners must be gone.
    page.wait_for_function(
        """() => {
            const spinners = document.querySelectorAll('.spinner-border');
            if (spinners.length) { return false; }
            const canvases = document.querySelectorAll('canvas');
            return Array.from(canvases).every((c) => c.width > 0 && c.height > 0);
        }""",
        timeout=15_000,
    )
    page.wait_for_timeout(600)


def apply_theme(page, theme: str) -> None:
    page.evaluate(
        """(t) => {
            localStorage.setItem('mao-theme', t);
            document.documentElement.setAttribute('data-theme', t);
            document.documentElement.setAttribute('data-bs-theme', t);
            window.dispatchEvent(new CustomEvent('mao:themechange', {detail: {theme: t}}));
        }""",
        theme,
    )
    page.wait_for_timeout(400)


def hide_transients(page) -> None:
    """Toasts are time-based and would make screenshots inconsistent."""
    page.evaluate(
        """() => {
            document.querySelectorAll('.toast-stack').forEach((el) => el.remove());
        }"""
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8100")
    parser.add_argument("--password", default="DemoPass123!")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    console_errors: list[str] = []
    written: list[Path] = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport=VIEWPORT,
            device_scale_factor=DEVICE_SCALE_FACTOR,
            color_scheme="light",
            reduced_motion="reduce",
        )
        page = context.new_page()

        page.on(
            "console",
            lambda msg: (
                console_errors.append(f"{page.url} :: {msg.text}")
                if msg.type == "error" and not any(s in msg.text for s in IGNORED_CONSOLE)
                else None
            ),
        )
        page.on("pageerror", lambda exc: console_errors.append(f"{page.url} :: {exc}"))

        sign_in(page, args.base_url, args.password)

        for theme in THEMES:
            for name, path in PAGES:
                page.goto(f"{args.base_url}{path}", wait_until="domcontentloaded")
                apply_theme(page, theme)
                settle(page)
                hide_transients(page)
                target = OUT_DIR / f"{name}-{theme}.png"
                page.screenshot(path=str(target))
                written.append(target)
                print(f"captured {target.relative_to(ROOT)}")

        context.close()  # storage state is discarded with the context
        browser.close()

    print(f"\n{len(written)} screenshot(s) written to {OUT_DIR.relative_to(ROOT)}")
    if console_errors:
        print("\nBrowser console errors detected:", file=sys.stderr)
        for error in dict.fromkeys(console_errors):
            print(f"  - {error}", file=sys.stderr)
        return 1
    print("No browser console errors.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
