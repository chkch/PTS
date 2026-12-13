"""Shared real Chromium fixture for browser regressions."""

import os

import pytest


@pytest.fixture(scope="module")
def chromium():
    executable = os.environ.get("PTS_TEST_CHROMIUM")
    if not executable:
        pytest.skip("set PTS_TEST_CHROMIUM to run the real browser regression")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=executable)
        yield browser
        browser.close()
