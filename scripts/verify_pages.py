"""Visit every page in both themes and report anything broken.

    python scripts/verify_pages.py [--base-url http://localhost:8100]

Checks each page for: HTTP failures, browser console errors, unreadable text
(text and background resolving to the same colour), and horizontal overflow.
Exits non-zero if anything fails, so it can gate a release.

Prerequisites: the stack is running and `manage.py seed_demo` has been run.
"""
from __future__ import annotations

import argparse
import sys

from playwright.sync_api import sync_playwright

DEMO_EMAIL = "owner@northstar.example.com"

PAGES = [
    ("Dashboard", "/dashboard/"),
    ("Accounts", "/accounts/"),
    ("Account groups", "/accounts/groups/"),
    ("Account group form", "/accounts/groups/new/"),
    ("Connect account", "/accounts/new/"),
    ("Workflows", "/workflows/"),
    ("Workflow builder", "/workflows/new/"),
    ("Workflow runs", "/runs/"),
    ("Start a run", "/runs/start/"),
    ("Schedule calendar", "/schedule/"),
    ("Schedule form", "/schedule/new/"),
    ("Approval center", "/approvals/"),
    ("Activity logs", "/activity/"),
    ("Notifications", "/notifications/"),
    ("Notification preferences", "/notifications/preferences/"),
    ("Egress profiles", "/egress/"),
    ("Egress form", "/egress/new/"),
    ("Provider integrations", "/providers/"),
    ("Team and roles", "/orgs/team/"),
    ("Organization settings", "/orgs/settings/"),
    ("API and webhooks", "/settings/api/"),
    ("Webhook deliveries", "/settings/api/webhooks/deliveries/"),
    ("System health", "/system/health/"),
    ("Profile", "/auth/profile/"),
    ("Not found (404)", "/this-page-does-not-exist/"),
]

PUBLIC_PAGES = [
    ("Login", "/auth/login/"),
    ("Register", "/auth/register/"),
    ("Password reset", "/auth/password-reset/"),
    ("Resend verification", "/auth/verify/resend/"),
]

THEMES = ("dark", "light")
IGNORED_CONSOLE = ("favicon",)


def check_readability(page) -> list[str]:
    """Flag text whose colour matches its own background, and page overflow."""
    return page.evaluate(
        """() => {
            const problems = [];
            const parse = (c) => (c.match(/[\\d.]+/g) || []).map(Number);
            // Walk up for the first opaque background. Returns null when an
            // ancestor paints a gradient/image, whose effective colour cannot be
            // read from computed style — those are checked visually instead.
            const bgOf = (el) => {
                let node = el;
                while (node && node !== document.documentElement) {
                    const style = getComputedStyle(node);
                    if (style.backgroundImage && style.backgroundImage !== 'none') { return null; }
                    const p = parse(style.backgroundColor);
                    if (p.length >= 3 && (p[3] === undefined || p[3] > 0.5)) { return p; }
                    node = node.parentElement;
                }
                return parse(getComputedStyle(document.body).backgroundColor);
            };
            const seen = new Set();
            document.querySelectorAll('body *').forEach((el) => {
                if (!el.textContent || !el.textContent.trim()) { return; }
                if (el.children.length) { return; }
                const style = getComputedStyle(el);
                if (style.visibility === 'hidden' || style.display === 'none') { return; }
                // Skip anything not actually laid out (collapsed menus, offcanvas).
                if (el.offsetParent === null && style.position !== 'fixed') { return; }
                const rect = el.getBoundingClientRect();
                if (rect.width === 0 || rect.height === 0) { return; }
                const fg = parse(style.color);
                if (fg[3] === 0) { return; }
                const bg = bgOf(el);
                if (bg === null) { return; }
                if (fg.length < 3 || bg.length < 3) { return; }
                const lum = (p) => {
                    const [r, g, b] = p.slice(0, 3).map((v) => {
                        v /= 255;
                        return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
                    });
                    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
                };
                const l1 = lum(fg), l2 = lum(bg);
                const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
                if (ratio < 2.0) {
                    const key = el.tagName + '|' + el.className;
                    if (!seen.has(key)) {
                        seen.add(key);
                        problems.push(
                            'unreadable (' + ratio.toFixed(2) + ':1) <' + el.tagName.toLowerCase() +
                            ' class="' + el.className + '"> "' +
                            el.textContent.trim().slice(0, 28) + '"'
                        );
                    }
                }
            });
            if (document.documentElement.scrollWidth > window.innerWidth + 2) {
                problems.push('horizontal overflow: scrollWidth=' +
                    document.documentElement.scrollWidth + ' > ' + window.innerWidth);
            }
            return problems;
        }"""
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8100")
    parser.add_argument("--password", default="DemoPass123!")
    args = parser.parse_args()

    failures: list[str] = []
    checked = 0

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 1440, "height": 1000}, reduced_motion="reduce"
        )
        page = context.new_page()
        console: list[str] = []
        page.on(
            "console",
            lambda m: (
                console.append(m.text)
                if m.type == "error" and not any(s in m.text for s in IGNORED_CONSOLE)
                else None
            ),
        )
        page.on("pageerror", lambda e: console.append(str(e)))

        # Public pages first, while signed out.
        for theme in THEMES:
            for name, path in PUBLIC_PAGES:
                console.clear()
                page.goto(f"{args.base_url}{path}", wait_until="networkidle")
                page.evaluate(
                    "(t) => { localStorage.setItem('mao-theme', t);"
                    " document.documentElement.setAttribute('data-theme', t);"
                    " document.documentElement.setAttribute('data-bs-theme', t); }",
                    theme,
                )
                page.wait_for_timeout(250)
                checked += 1
                for problem in check_readability(page) + console:
                    failures.append(f"[{theme}] {name} ({path}): {problem}")

        page.goto(f"{args.base_url}/auth/login/", wait_until="networkidle")
        page.fill('input[name="email"]', DEMO_EMAIL)
        page.fill('input[name="password"]', args.password)
        page.click('button[type="submit"]')
        page.wait_for_url(f"{args.base_url}/dashboard/", timeout=15_000)

        for theme in THEMES:
            for name, path in PAGES:
                console.clear()
                response = page.goto(f"{args.base_url}{path}", wait_until="networkidle")
                expected = 404 if "does-not-exist" in path else 200
                if response and response.status != expected:
                    failures.append(
                        f"[{theme}] {name} ({path}): HTTP {response.status}, expected {expected}"
                    )
                if expected == 404:
                    # The browser logs the deliberate 404 itself; that is the
                    # point of this check, not a defect.
                    console.clear()
                page.evaluate(
                    "(t) => { localStorage.setItem('mao-theme', t);"
                    " document.documentElement.setAttribute('data-theme', t);"
                    " document.documentElement.setAttribute('data-bs-theme', t);"
                    " window.dispatchEvent(new CustomEvent('mao:themechange', {detail:{theme:t}})); }",
                    theme,
                )
                page.wait_for_timeout(300)
                checked += 1
                for problem in check_readability(page) + console:
                    failures.append(f"[{theme}] {name} ({path}): {problem}")
                print(f"  checked [{theme}] {name}")

        # The toggle itself must actually flip the document.
        page.goto(f"{args.base_url}/dashboard/", wait_until="networkidle")
        page.evaluate("() => localStorage.removeItem('mao-theme')")
        page.reload(wait_until="networkidle")
        before = page.get_attribute("html", "data-theme")
        page.click("[data-theme-toggle]")
        page.wait_for_timeout(300)
        after = page.get_attribute("html", "data-theme")
        stored = page.evaluate("() => localStorage.getItem('mao-theme')")
        if before == after:
            failures.append(f"theme toggle did not change the theme (stayed {before})")
        if stored != after:
            failures.append(f"theme preference not persisted (stored={stored}, active={after})")
        page.reload(wait_until="networkidle")
        if page.get_attribute("html", "data-theme") != after:
            failures.append("theme preference did not survive a reload")
        print(f"  toggle: {before} -> {after}, persisted as {stored}, survives reload")

        context.close()
        browser.close()

    print(f"\nChecked {checked} page renders across {len(THEMES)} themes.")
    if failures:
        print(f"\n{len(failures)} problem(s) found:", file=sys.stderr)
        for failure in dict.fromkeys(failures):
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print("No problems found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
