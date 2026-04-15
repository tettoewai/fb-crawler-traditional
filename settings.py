import os
from selenium import webdriver
from selenium.webdriver.firefox.firefox_binary import FirefoxBinary
from dotenv import load_dotenv, find_dotenv

load_dotenv(find_dotenv())

# User credentials
EMAIL = os.getenv("EMAIL")
PASSWORD = os.getenv("PASSWORD")
# Exact Facebook profile name shown after "Comment as …" in the composer (optional).
FB_ACCOUNT_DISPLAY_NAME = os.getenv("FB_ACCOUNT_DISPLAY_NAME", "").strip()
FB_SEARCH_KEYWORDS = [
    keyword.strip()
    for keyword in os.getenv("FB_SEARCH_KEYWORDS", "").split(",")
    if keyword.strip()
]
FB_SEARCH_URL_TEMPLATE = os.getenv(
    "FB_SEARCH_URL_TEMPLATE",
    "https://www.facebook.com/search/top?q={query}&filters=eyJyZWNlbnRfcG9zdHM6MCI6IntcIm5hbWVcIjpcInJlY2VudF9wb3N0c1wiLFwiYXJnc1wiOlwiXCJ9In0%3D",
)
USE_PYAUTOGUI_TIMESTAMP_HOVER = os.getenv(
    "USE_PYAUTOGUI_TIMESTAMP_HOVER", "1"
).strip().lower() in ("1", "true", "yes", "on")
TIMESTAMP_HOVER_MOVE_DURATION = float(os.getenv("TIMESTAMP_HOVER_MOVE_DURATION", "0.2"))
TIMESTAMP_HOVER_SETTLE_SECONDS = float(os.getenv("TIMESTAMP_HOVER_SETTLE_SECONDS", "1.2"))
TIMESTAMP_HOVER_COORD_SCALE = float(os.getenv("TIMESTAMP_HOVER_COORD_SCALE", "1.0"))

# Residential proxy (optional — leave blank to disable)
PROXY_HOST = os.getenv("PROXY_HOST", "").strip()
PROXY_PORT = int(os.getenv("PROXY_PORT", "0") or "0")
PROXY_USER = os.getenv("PROXY_USER", "").strip()
PROXY_PASS = os.getenv("PROXY_PASS", "").strip()

# Required binaries
BROWSER_EXE = '/Applications/Firefox.app/Contents/MacOS/firefox'
GECKODRIVER = '/opt/homebrew/bin/geckodriver'
FIREFOX_BINARY = FirefoxBinary(BROWSER_EXE)

#  Code to disable notifications pop up of Chrome Browser
PROFILE = webdriver.FirefoxProfile()
# PROFILE.DEFAULT_PREFERENCES['frozen']['javascript.enabled'] = False
PROFILE.set_preference("dom.webnotifications.enabled", False)
PROFILE.set_preference("app.update.enabled", False)

# --- Anti-fingerprint preferences ---
PROFILE.set_preference("media.peerconnection.enabled", False)          # disable WebRTC leak
PROFILE.set_preference("privacy.trackingprotection.enabled", True)
PROFILE.set_preference("datareporting.healthreport.uploadEnabled", False)
PROFILE.set_preference("datareporting.policy.dataSubmissionEnabled", False)
PROFILE.set_preference("toolkit.telemetry.reportingpolicy.firstRun", False)

# --- Proxy configuration (only applied when PROXY_HOST is set) ---
if PROXY_HOST and PROXY_PORT:
    PROFILE.set_preference("network.proxy.type", 1)
    PROFILE.set_preference("network.proxy.http", PROXY_HOST)
    PROFILE.set_preference("network.proxy.http_port", PROXY_PORT)
    PROFILE.set_preference("network.proxy.ssl", PROXY_HOST)
    PROFILE.set_preference("network.proxy.ssl_port", PROXY_PORT)
    PROFILE.set_preference("network.proxy.no_proxies_on", "")

PROFILE.update_preferences()
