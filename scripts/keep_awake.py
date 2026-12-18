"""Open the public Atlas app in a headless browser so Streamlit Community Cloud
counts it as a visit. If the app is asleep, click the wake-up button.

Plain HTTP requests don't work: they only fetch a static HTML shell and never
start the app. A real browser opens the WebSocket connection that does.
"""
import os
import sys
from playwright.sync_api import sync_playwright

APP_URL = os.environ.get("APP_URL", "https://project-atlas-8vwappjmulurmuarlbfbgcc.streamlit.app/")
WAKE_TEXT = "Yes, get this app back up"


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(APP_URL, wait_until="domcontentloaded", timeout=90_000)
        page.wait_for_timeout(10_000)

        wake = page.get_by_role("button", name=WAKE_TEXT)
        if wake.count() > 0:
            print("App was asleep. Clicking wake-up button.")
            wake.first.click()
            page.wait_for_timeout(60_000)  # give the app time to boot
        else:
            print("App was awake. Visit recorded.")
            page.wait_for_timeout(20_000)  # stay long enough to count as traffic

        still_asleep = page.get_by_role("button", name=WAKE_TEXT).count() > 0
        browser.close()
        if still_asleep:
            print("App still shows the sleep screen.")
            sys.exit(1)
        print("Done.")


if __name__ == "__main__":
    main()
