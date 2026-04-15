from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.common.action_chains import ActionChains
from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
)
from selenium.webdriver.firefox.options import Options
import sys
import time
import calendar
import html
from datetime import datetime
import json
import os
from urllib.parse import quote_plus
import re
import utils
import random
from settings import (
    BROWSER_EXE,
    FIREFOX_BINARY,
    GECKODRIVER,
    PROFILE,
    FB_SEARCH_URL_TEMPLATE,
    FB_ACCOUNT_DISPLAY_NAME,
    USE_PYAUTOGUI_TIMESTAMP_HOVER,
    TIMESTAMP_HOVER_MOVE_DURATION,
    TIMESTAMP_HOVER_SETTLE_SECONDS,
    TIMESTAMP_HOVER_COORD_SCALE,
    PROXY_USER,
    PROXY_PASS,
)
from bs4 import BeautifulSoup, NavigableString
from dataclasses import dataclass, field

import pyautogui


@dataclass
class HoverResult:
    """Structured outcome of a single post timestamp hover attempt."""
    tooltip: str = ""
    selector_used: str = ""
    attempt_count: int = 0
    source: str = ""          # "tooltip_dom" | "aria_label" | "title_attr" | "datetime_attr" | ""
    success: bool = False

    def __str__(self):
        if not self.success:
            return ""
        return self.tooltip


# Substrings stripped from scraped post text (Facebook chrome / repeated UI).
FACEBOOK_UI_TEXTS = [
    "Facebook",
    "Send message",
    "Photos from",
    "Shared with Public",
    "m.me",
    "Comment as",
    "တက် တိုး ဝေ"
]


def _strip_facebook_ui_text(text, author=None):
    """Remove Facebook chrome from post body text (composer, Follow button bleed, footer)."""
    text = utils.strip_author_artifacts_from_text(text or "", author)
    # "Comment as Your Name" (composer chrome); name must match .env FB_ACCOUNT_DISPLAY_NAME.
    if FB_ACCOUNT_DISPLAY_NAME:
        # No trailing \\b: Myanmar names may not satisfy ASCII-style word boundaries.
        text = re.sub(
            r"(?i)\bcomment\s+as\s+" + re.escape(FB_ACCOUNT_DISPLAY_NAME),
            "",
            text,
        )
    for phrase in FACEBOOK_UI_TEXTS:
        if not phrase:
            continue
        if phrase.casefold() == "comment as":
            text = re.sub(r"(?i)\bcomment\s+as\b", "", text)
        else:
            text = re.sub(re.escape(phrase), "", text, flags=re.IGNORECASE)
    return " ".join(text.split())


class CollectPosts(object):
    """Collector of recent FaceBook posts.
           Note: We bypass the FaceBook-Graph-API by using a 
           selenium FireFox instance! 
           This is against the FB guide lines and thus not allowed.

           USE THIS FOR EDUCATIONAL PURPOSES ONLY. DO NOT ACTAULLY RUN IT.
    """

    # Realistic Firefox user-agent strings; one is chosen at random per session.
    _USER_AGENTS = [
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:128.0) Gecko/20100101 Firefox/128.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:127.0) Gecko/20100101 Firefox/127.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:126.0) Gecko/20100101 Firefox/126.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0",
        "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
        "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:127.0) Gecko/20100101 Firefox/127.0",
    ]

    def __init__(
        self,
        keywords=None,
        urls=None,
        file="posts.jsonl",
        depth=5,
        delay=2,
        post_interval=20.0,
        max_session_minutes=60,
    ):
        self.keywords = keywords or []
        self.urls = urls or []
        self.out_file = file
        # ``depth`` is the target number of unique posts per URL (not scroll count).
        self.depth = depth
        self.delay = delay
        # Seconds to wait after each *saved* post while still below ``depth`` (throttle / let feed load).
        self.post_interval = max(0.0, float(post_interval))
        # Maximum minutes per scraping session before the loop exits.
        self.max_session_minutes = max(1, int(max_session_minutes))
        self._session_start = time.time()

        # browser instance
        options = Options()
        if FIREFOX_BINARY:
            options.binary_location = FIREFOX_BINARY
        
        # Pick a random user-agent for this session.
        chosen_ua = random.choice(self._USER_AGENTS)
        print(f"[init] Using User-Agent: {chosen_ua}", flush=True)

        # Add options to avoid detection
        options.set_preference("dom.webdriver.enabled", False)
        options.set_preference("useAutomationExtension", False)
        options.set_preference("general.useragent.override", chosen_ua)
        
        if PROFILE:
            self.browser = webdriver.Firefox(
                executable_path=GECKODRIVER,
                firefox_profile=PROFILE,
                options=options
            )
        else:
            self.browser = webdriver.Firefox(
                executable_path=GECKODRIVER,
                options=options
            )
        
        self.session_file = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "facebook_session.json",
        )
        utils.init_posts_file(self.out_file)
        self.seen_post_fingerprints = utils.load_existing_post_fingerprints(self.out_file)
        if self.seen_post_fingerprints:
            print(
                f"Loaded {len(self.seen_post_fingerprints)} existing posts from {self.out_file} for de-duplication.",
                flush=True,
            )

    # Stop scrolling after this many consecutive loads that yielded no new posts.
    _MAX_STAGNANT_SCROLLS = 8

    # Page title / body substrings that indicate a soft-ban or checkpoint.
    _BLOCK_PHRASES = [
        "you can't use this feature right now",
        "confirm your identity",
        "temporarily blocked",
        "suspicious activity",
        "account has been disabled",
        "your account has been locked",
        "try again later",
        "we limit how often",
        "unusual activity",
    ]


    def _human_pause(self, min_sec=0.8, max_sec=1.5):
        time.sleep(random.uniform(min_sec, max_sec))

    def _session_expired(self):
        """Return True when the session has run longer than max_session_minutes."""
        elapsed = (time.time() - self._session_start) / 60.0
        if elapsed >= self.max_session_minutes:
            print(
                f"[session] Time limit reached ({elapsed:.1f} min >= {self.max_session_minutes} min). "
                "Stopping to avoid detection.",
                flush=True,
            )
            return True
        return False

    def _check_for_blocks(self):
        """
        Inspect the current page for soft-ban / checkpoint indicators.
        If detected, saves a screenshot and exits immediately.
        """
        try:
            title = (self.browser.title or "").lower()
            for phrase in self._BLOCK_PHRASES:
                if phrase in title:
                    print(f"[BLOCK DETECTED] Page title matched: {phrase!r}", flush=True)
                    self._save_block_screenshot()
                    sys.exit(1)
            # Also sample a portion of the visible page source.
            try:
                body_text = self.browser.execute_script(
                    "return (document.body && document.body.innerText) ? "
                    "document.body.innerText.toLowerCase().slice(0, 3000) : '';"
                ) or ""
            except Exception:
                body_text = ""
            for phrase in self._BLOCK_PHRASES:
                if phrase in body_text:
                    print(f"[BLOCK DETECTED] Page body matched: {phrase!r}", flush=True)
                    self._save_block_screenshot()
                    sys.exit(1)
        except SystemExit:
            raise
        except Exception as exc:
            print(f"[block check] Error during check: {exc}", flush=True)

    def _save_block_screenshot(self):
        try:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = f"block_detected_{ts}.png"
            self.browser.save_screenshot(path)
            print(f"[BLOCK DETECTED] Screenshot saved to {path}. Halting.", flush=True)
        except Exception:
            pass

    def _scroll_comet_feed(self):
        """Scroll the Comet main column / inner overflow pane; window-only scroll often loads nothing."""
        self.browser.execute_script(
            """
            const step = Math.max(240, Math.floor(window.innerHeight * 0.88));
            function scrollEl(el) {
                if (!el) return false;
                if (el.scrollHeight > el.clientHeight + 40) {
                    const maxTop = el.scrollHeight - el.clientHeight;
                    el.scrollTop = Math.min(el.scrollTop + step, maxTop);
                    return true;
                }
                return false;
            }
            const main = document.querySelector('[role="main"]');
            if (main && scrollEl(main)) return;
            if (main) {
                let best = null, bestH = 0;
                for (const n of main.querySelectorAll("*")) {
                    try {
                        const st = getComputedStyle(n);
                        const oy = st.overflowY;
                        if (oy !== "auto" && oy !== "scroll") continue;
                        if (n.scrollHeight > n.clientHeight + 80 && n.scrollHeight > bestH) {
                            bestH = n.scrollHeight;
                            best = n;
                        }
                    } catch (e) {}
                }
                if (best && scrollEl(best)) return;
            }
            window.scrollBy(0, step);
            const de = document.documentElement;
            if (de.scrollHeight > de.clientHeight + 40)
                de.scrollTop = Math.min(de.scrollTop + step, de.scrollHeight - de.clientHeight);
            if (document.body.scrollHeight > window.innerHeight + 40)
                document.body.scrollTop = Math.min(
                    document.body.scrollTop + step,
                    document.body.scrollHeight - window.innerHeight,
                );
            """
        )

    def _natural_scroll(self):
        """Scroll down with occasional small back-scroll to mimic a person reading."""
        if random.random() < 0.3:
            up_px = random.randint(80, 220)
            self.browser.execute_script(f"window.scrollBy(0, -{up_px});")
            self._human_pause(0.4, 1.2)
        self._scroll_comet_feed()

    def _click_search_load_more(self):
        """Click bottom-of-search controls that load more rows (locale-specific text)."""
        try:
            return bool(
                self.browser.execute_script(
                    """
                    const want = [
                        "see more results", "more results", "load more", "show more"
                    ];
                    const root = document.querySelector('[role="main"]') || document.body;
                    const nodes = root.querySelectorAll(
                        '[role="button"], [role="link"], a, span, div'
                    );
                    for (const el of nodes) {
                        const t = (el.textContent || "").trim().toLowerCase();
                        if (!t || t.length > 120) continue;
                        if (!want.some((w) => t === w || t.includes(w))) continue;
                        const r = el.getBoundingClientRect();
                        if (r.width < 2 || r.height < 2) continue;
                        if (t === "see more" && !t.includes("result")) continue;
                        el.click();
                        return true;
                    }
                    return false;
                    """
                )
            )
        except Exception:
            return False

    def _nudge_feed_for_more_cards(self, card_elements):
        """Scroll the real feed + last card; Comet often needs several nudges before new nodes mount."""
        if card_elements:
            try:
                self.browser.execute_script(
                    "arguments[0].scrollIntoView({block: 'end', behavior: 'instant'});",
                    card_elements[-1],
                )
                self._human_pause(0.25, 0.25)
            except Exception:
                pass
        clicked = self._click_search_load_more()
        if clicked:
            d = max(0.5, self.delay * 0.5)
            self._human_pause(d, d)
        for _ in range(3):
            self._natural_scroll()
            d = max(0.35, self.delay * 0.4)
            self._human_pause(d, d)

    def _expand_see_more(self, root_el=None):
        """Expand collapsed post text. If ``root_el`` is set, only nodes inside that card are clicked."""
        try:
            if root_el is None:
                self.browser.execute_script("""
                    const root = document;
                    const nodes = Array.from(root.querySelectorAll('span, div, a'));
                    nodes
                      .filter((node) => /^(see more|...\\s*more)$/i.test((node.textContent || '').trim()))
                      .forEach((node) => { try { node.click(); } catch (e) {} });
                """)
            else:
                self.browser.execute_script(
                    """
                    const root = arguments[0];
                    if (!root || !root.querySelectorAll) return;
                    const nodes = Array.from(root.querySelectorAll('span, div, a'));
                    nodes
                      .filter((node) => /^(see more|...\\s*more)$/i.test((node.textContent || '').trim()))
                      .forEach((node) => { try { node.click(); } catch (e) {} });
                    """,
                    root_el,
                )
        except Exception:
            pass
        self._human_pause(0.15, 0.15)

    _TIMESTAMP_TEXT_RE = re.compile(
        r"""
        ^\s*
        (
            \d{1,2}\s*[hms]                        # "3h", "45m"
        | \d{1,2}\s*(hr?s?|min|sec)              # "2 hrs", "45 min"
        | (just\s*now|yesterday)
        | (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*   # month name start
            \s+\d{1,2}                             # + day number
            (\s+at\s+\d{1,2}:\d{2}\s*(am|pm))?    # optional "at 6:10 PM"
        | \d{1,2}[/\-\.]\d{1,2}([/\-\.]\d{2,4})?
        )
        \s*$
        """,
        re.IGNORECASE | re.VERBOSE,
    )

    def _read_tooltip_text(self):
        """Grab the visible tooltip Facebook shows on timestamp hover (single read)."""
        try:
            text = self.browser.execute_script(
                """
                // Comet tooltip is usually role="tooltip" or a div with data-visualcompletion
                const tip = document.querySelector(
                    '[role="tooltip"], [data-testid="tooltip"], [class*="tooltip"]'
                );
                if (tip) {
                    const t = (tip.innerText || tip.textContent || '').trim();
                    if (t) return t;
                }
                // Fallback: any visible layer appended near body with short date-like text
                for (const el of document.querySelectorAll('body > div[style*="position"]')) {
                    const t = (el.innerText || '').trim();
                    if (t && t.length < 60 && /\\d{4}/.test(t)) return t;
                }
                return null;
                """
            )
            return text or ""
        except Exception:
            return ""

    def _poll_tooltip_text(self, poll_interval=0.4, max_polls=20):
        """
        Poll the DOM for a tooltip up to ``max_polls`` times, returning as soon as
        a non-empty value is found.  This is far more reliable than a single read
        after a fixed sleep because Facebook's tooltip can appear at any point after
        mouse-enter.
        """
        for i in range(max_polls):
            text = self._read_tooltip_text()
            if text:
                print(
                    f"[hover debug] tooltip appeared after {i + 1} poll(s): {text!r}",
                    flush=True,
                )
                return text
            self._human_pause(poll_interval, poll_interval)
        return ""

    def _fallback_timestamp_from_element(self, el):
        """
        When no DOM tooltip is found, try to extract a timestamp directly from
        element attributes: aria-label, title, datetime (on <time>), data-utime.
        Returns (text, source) or ("", "").
        """
        try:
            for attr, src in (
                ("aria-label", "aria_label"),
                ("title", "title_attr"),
                ("datetime", "datetime_attr"),
                ("data-utime", "data_utime"),
            ):
                val = (el.get_attribute(attr) or "").strip()
                if not val:
                    continue
                if attr == "data-utime":
                    val = self._format_unix_utime(val)
                if val:
                    print(
                        f"[hover debug] fallback attr '{attr}' -> {val!r}",
                        flush=True,
                    )
                    return val, src
        except Exception:
            pass
        return "", ""

    TIMESTAMP_HOVER_SELECTOR = [
        "a[href*='permalink.php']",
        "a[href*='/posts/']",
        "a[href^='?__cft__'][target='_blank']",
        "a[href*='__tn__=%2CO%2CP-R']",
        "a[aria-label*=' at ']",
        "a[aria-label*='AM'], a[aria-label*='PM']",
        "time[datetime]",
        "time",
        "abbr[data-utime]",
        ".x193iqb6 span > span",   # keep as fallback
    ]

    def _looks_like_timestamp_node(self, el):
        try:
            tag = (el.tag_name or "").lower()
            text = (el.text or "").strip()
            if text and self._TIMESTAMP_TEXT_RE.match(text):
                return True
            aria = (el.get_attribute("aria-label") or "").strip()
            if aria and (
                self._TIMESTAMP_TEXT_RE.search(aria)
                or " at " in aria.lower()
                or re.search(r"\b(am|pm)\b", aria, flags=re.IGNORECASE)
            ):
                return True
            title = (el.get_attribute("title") or "").strip()
            if title and (
                self._TIMESTAMP_TEXT_RE.search(title)
                or " at " in title.lower()
                or re.search(r"\b(am|pm)\b", title, flags=re.IGNORECASE)
            ):
                return True
            if tag in ("time", "abbr"):
                return True
            href = (el.get_attribute("href") or "").strip().lower()
            if tag == "a" and (
                "permalink.php" in href
                or "/posts/" in href
                or "__tn__=" in href
                or "__cft__" in href
                or "#?acg" in href
            ):
                return True
        except Exception:
            return False
        return False

    def _bezier_move(self, target_x, target_y, duration=0.3):
        """
        Move the mouse from its current position to (target_x, target_y) along a
        cubic Bezier curve with two random control points, producing a natural
        curved path rather than a straight line.
        """
        if pyautogui is None:
            return
        try:
            start_x, start_y = pyautogui.position()
            steps = random.randint(20, 40)
            # Random control points offset from the midpoint of the straight path.
            mid_x = (start_x + target_x) / 2
            mid_y = (start_y + target_y) / 2
            spread = max(40, int(abs(target_x - start_x) * 0.3 + abs(target_y - start_y) * 0.3))
            cp1_x = mid_x + random.randint(-spread, spread)
            cp1_y = mid_y + random.randint(-spread, spread)
            cp2_x = mid_x + random.randint(-spread, spread)
            cp2_y = mid_y + random.randint(-spread, spread)
            step_duration = max(0.005, duration / steps)
            for i in range(steps + 1):
                t = i / steps
                # Cubic Bezier interpolation: B(t) = (1-t)^3 P0 + 3(1-t)^2 t P1 + 3(1-t) t^2 P2 + t^3 P3
                inv = 1 - t
                px = (inv**3 * start_x + 3 * inv**2 * t * cp1_x +
                      3 * inv * t**2 * cp2_x + t**3 * target_x)
                py = (inv**3 * start_y + 3 * inv**2 * t * cp1_y +
                      3 * inv * t**2 * cp2_y + t**3 * target_y)
                pyautogui.moveTo(int(px), int(py), duration=step_duration)
        except Exception as exc:
            print(f"[bezier move] error: {exc}", flush=True)

    def _hover_element_with_pyautogui(self, el):
        if pyautogui is None or not USE_PYAUTOGUI_TIMESTAMP_HOVER:
            return False
        try:
            pos = self.browser.execute_script(
                """
                try {
                    const node = arguments[0];
                    if (!node || !node.isConnected) return null;
                    const r = node.getBoundingClientRect();
                    // If element has no area, it's probably not visible
                    if (r.width === 0 || r.height === 0) return null;
                    const winX = window.screenX || window.screenLeft || 0;
                    const winY = window.screenY || window.screenTop || 0;
                    const chromeH = (window.outerHeight || 0) - (window.innerHeight || 0);
                    return {
                        x: winX + r.left + r.width / 2,
                        y: winY + chromeH + r.top + r.height / 2,
                    };
                } catch (e) {
                    return null;
                }
                """,
            )
            if not pos:
                return False

            scale = TIMESTAMP_HOVER_COORD_SCALE if TIMESTAMP_HOVER_COORD_SCALE > 0 else 1.0
            x = int(max(0, round(float(pos.get("x", 0)) * scale)))
            y = int(max(0, round(float(pos.get("y", 0)) * scale)))
            print(f"[hover debug] moving to x={x} y={y} (scale={scale})", flush=True)
            # Move away first so Facebook registers mouse-enter on the element.
            self._bezier_move(x + 300, y, duration=0.15)
            self._human_pause(0.05, 0.1)
            self._bezier_move(x, y, duration=max(0.15, TIMESTAMP_HOVER_MOVE_DURATION))
            return True
        except Exception as exc:
            print(f"[hover debug] pyautogui error: {exc}", flush=True)
            return False

    def _hover_element_with_selenium(self, el):
        try:
            self.browser.execute_script(
                "arguments[0].scrollIntoView({block:'center', inline:'nearest', behavior:'instant'});",
                el,
            )
            self._human_pause(0.2, 0.2)
            ActionChains(self.browser).move_to_element(el).pause(
                max(0.1, TIMESTAMP_HOVER_MOVE_DURATION)
            ).perform()
            print("[hover debug] used selenium ActionChains hover", flush=True)
            return True
        except Exception as exc:
            print(f"[hover debug] selenium hover error: {exc}", flush=True)
            return False

    def _unhover_timestamp(self):
        try:
            # Move pointer to a safe absolute viewport point so tooltip can close.
            self.browser.execute_script("window.scrollBy(0, 1);")
            if pyautogui is not None:
                pos = self.browser.execute_script(
                    """
                    const winX = window.screenX || window.screenLeft || 0;
                    const winY = window.screenY || window.screenTop || 0;
                    const chromeH = (window.outerHeight || 0) - (window.innerHeight || 0);
                    return { x: winX + 30, y: winY + chromeH + 30 };
                    """
                )
                if pos:
                    scale = TIMESTAMP_HOVER_COORD_SCALE if TIMESTAMP_HOVER_COORD_SCALE > 0 else 1.0
                    x = int(max(0, round(float(pos.get("x", 30)) * scale)))
                    y = int(max(0, round(float(pos.get("y", 30)) * scale)))
                    pyautogui.moveTo(x, y, duration=0.1)
                else:
                    ActionChains(self.browser).move_to_element_with_offset(
                        self.browser.find_element(By.TAG_NAME, "body"),
                        5,
                        5,
                    ).pause(0.1).perform()
            else:
                ActionChains(self.browser).move_to_element_with_offset(
                    self.browser.find_element(By.TAG_NAME, "body"),
                    5,
                    5,
                ).pause(0.1).perform()
            print("[hover debug] unhovered timestamp", flush=True)
            return True
        except Exception as exc:
            print(f"[hover debug] unhover error: {exc}", flush=True)
            return False

    # How many times to retry a hover on a single element before moving on.
    _HOVER_MAX_RETRIES = 3
    # Base sleep between retries (seconds); doubles each attempt.
    _HOVER_RETRY_BASE_SLEEP = 0.3

    def _find_main_post_timestamp_element(self, card_el, card_refetch=None):
        """
        Return the timestamp element belonging to the main post (not a shared/embedded post).

        On StaleElementReferenceException, retries up to 3 times. Pass ``card_refetch`` (no-arg
        callable returning a fresh card WebElement or None) so the card root can be re-resolved
        after the DOM node is discarded.
        """
        current = card_el
        for attempt in range(3):
            if current is None:
                return None
            try:
                current.is_enabled()
                # Get all timestamp candidates within the card
                candidates = []
                for css in self.TIMESTAMP_HOVER_SELECTOR:
                    elements = current.find_elements(By.CSS_SELECTOR, css)
                    for el in elements:
                        if el.is_displayed() and self._looks_like_timestamp_node(el):
                            candidates.append(el)

                if not candidates:
                    return None

                # Score each candidate: lower score = better (closer to header, not inside shared)
                scored = []
                for el in candidates:
                    score = 0
                    # Penalize if inside a nested article (shared post)
                    try:
                        parent_article = el.find_element(
                            By.XPATH, "./ancestor::div[@role='article'][1]"
                        )
                        # If the parent article is not the same as the top-level card, it's a shared post
                        if parent_article != current:
                            score += 100  # heavy penalty
                    except Exception:
                        pass

                    # Prefer elements that are closer to the top of the card
                    try:
                        y_pos = el.location["y"]
                        # Lower y means higher up on the page
                        score += y_pos / 100  # small additive so we pick the topmost among good ones
                    except Exception:
                        pass

                    # Prefer elements that are direct children of the post header container
                    try:
                        # Look for author name near this timestamp (within 2 parent levels)
                        author_near = el.find_elements(
                            By.XPATH,
                            ".//ancestor::*[2]//a[contains(@href, '/profile.php') or contains(@href, '/people/')]",
                        )
                        if author_near:
                            score -= 20  # bonus: close to author
                    except Exception:
                        pass

                    scored.append((score, el))

                # Return the element with the lowest score
                scored.sort(key=lambda x: x[0])
                best_el = scored[0][1]
                print(
                    f"[timestamp selection] selected element with score {scored[0][0]}",
                    flush=True,
                )
                return best_el

            except StaleElementReferenceException:
                if card_refetch is None or attempt == 2:
                    print(
                        f"[timestamp selection] stale element, giving up "
                        f"(attempt {attempt + 1}, refetch={'yes' if card_refetch else 'no'})",
                        flush=True,
                    )
                    return None
                current = card_refetch()
                print(
                    f"[timestamp selection] stale card/candidate, refetching "
                    f"(attempt {attempt + 1} → {attempt + 2})",
                    flush=True,
                )
                self._human_pause(0.15, 0.35)
                continue
            except Exception as e:
                print(f"[timestamp selection] error: {e}", flush=True)
                return None
        return None
    
    def _focus_timestamp_element(self, el):
        try:
            self.browser.execute_script(
                "arguments[0].scrollIntoView({block: 'center', inline: 'center', behavior: 'smooth'});",
                el
            )
            self._human_pause(0.5, 0.5)  # ← increase from 0.3 to 0.5 sec
            return True
        except Exception as e:
            print(f"[focus] failed: {e}")
            return False

    def _hover_post_timestamp(self, scope_el, seconds=8.0, card_refetch=None) -> HoverResult:
        result = HoverResult()
        if scope_el is None:
            return result

        settle = max(TIMESTAMP_HOVER_SETTLE_SECONDS, float(seconds))
        poll_interval = 0.35
        max_polls = max(4, int(settle / poll_interval))

        for attempt in range(1, self._HOVER_MAX_RETRIES + 1):
            # Re-fetch a fresh element each time (``card_refetch`` helps if the card went stale)
            timestamp_el = self._find_main_post_timestamp_element(
                scope_el, card_refetch=card_refetch
            )
            if not timestamp_el:
                return result
            
            result.attempt_count = attempt
            self._focus_timestamp_element(timestamp_el)

            hovered = self._hover_element_with_pyautogui(timestamp_el)
            if not hovered:
                hovered = self._hover_element_with_selenium(timestamp_el)
                
            if not hovered:
                break

            tooltip = self._poll_tooltip_text(poll_interval=poll_interval, max_polls=max_polls)
            self._unhover_timestamp()

            if tooltip:
                result.tooltip = tooltip
                result.success = True
                result.source = "tooltip_dom"
                print(f"[hover debug] ✓ resolved after {attempt} attempt(s): {tooltip!r}", flush=True)
                return result

            backoff = self._HOVER_RETRY_BASE_SLEEP * (2 ** (attempt - 1))
            print(f"[hover debug] attempt {attempt} failed, retry in {backoff:.2f}s", flush=True)
            self._human_pause(backoff, backoff)

        # Fallback to attribute extraction on the same element
        fallback_text, fallback_src = self._fallback_timestamp_from_element(timestamp_el)
        if fallback_text:
            result.tooltip = fallback_text
            result.source = fallback_src
            result.success = True
            print(f"[hover debug] fallback attr '{fallback_src}': {fallback_text!r}", flush=True)
            return result

        return result

    def _post_body_text(self, post):
        # Facebook often renders emoji as <img alt="✅">; get_text() skips those alts.
        # Use len >= 2 so split text nodes (e.g. "Pa" + " Pa" in "Join Pa Pa group") are not dropped.
        chunks = []
        for node in post.descendants:
            if isinstance(node, NavigableString):
                t = str(node).strip()
                if t and len(t) >= 2:
                    chunks.append(t)
            elif getattr(node, "name", None) == "img":
                alt = (node.get("alt") or "").strip()
                if alt and len(alt) >= 2:
                    chunks.append(alt)
        return utils.strip(" ".join(chunks))

    _AUTHOR_HREF_BLOCKLIST = (
        "/posts/",
        "/groups/",
        "/group/",
        "/watch",
        "/reel",
        "/photo",
        "/videos/",
        "/search",
        "/hashtag/",
        "l.php",
        "/login",
        "privacy_sandbox",
        "/events/",
        "/marketplace",
        "/gaming",
        "/story.php",
        "/permalink/",
    )

    def _anchor_visible_name(self, anchor):
        text = anchor.get_text(" ", strip=True)
        if text:
            return text
        label = (anchor.get("aria-label") or "").strip()
        if label and label.lower() not in ("link", "open link"):
            return label
        return ""

    def _facebook_href_for_matching(self, href):
        if not href:
            return ""
        h = href.strip()
        if h.startswith("/"):
            h = "https://www.facebook.com" + h
        return h.lower()

    def _href_looks_like_actor_profile(self, href):
        h = self._facebook_href_for_matching(href)
        if not h or ("facebook.com" not in h and "fb.com" not in h):
            return False
        # Group post author links use /groups/{group_id}/user/{user_id}/ — treat as actor profile.
        if "/groups/" in h and "/user/" in h:
            return True
        if any(b in h for b in self._AUTHOR_HREF_BLOCKLIST):
            return False
        if "profile.php" in h or "/people/" in h:
            return True
        try:
            tail = h.split("facebook.com/", 1)[1].split("?", 1)[0].strip("/")
        except IndexError:
            return False
        parts = [p for p in tail.split("/") if p]
        if not parts:
            return False
        # Legacy Facebook Page URLs: /pages/PageSlug/123 — first segment is "pages" but this is still the actor.
        if parts[0] == "pages":
            if len(parts) < 2:
                return False
            return parts[1].lower() not in ("plugins", "manage")
        if parts[0] == "pg" and len(parts) >= 2:
            return True
        first = parts[0]
        reserved = {
            "www", "web", "groups", "watch", "reel", "marketplace",
            "events", "share", "stories", "photo", "photos",
            "search", "gaming", "hashtag", "hashtags",
        }
        return first not in reserved

    # Facebook photo/video accessibility strings on links — not page/person names.
    _AUTHOR_IMAGE_META_PREFIXES = (
        "may be an image of",
        "may be a video of",
        "may be a meme of",
        "may be a graphic of",
        "may be an illustration of",
        "may be a cartoon of",
        "image may contain",
        "possibly contains:",
    )

    def _is_valid_author_visible_name(self, name):
        if not name or len(name) < 2:
            return False
        low = name.lower()
        if low in ("see more", "like", "comment", "share", "follow", "facebook"):
            return False
        if name.lstrip().startswith("#"):
            return False
        if any(low.startswith(p) for p in self._AUTHOR_IMAGE_META_PREFIXES):
            return False
        
        # NEW: reject privacy labels
        if re.search(r'shared with (public|friends|only me)', name, re.IGNORECASE):
            return False
        
        # Currency and price patterns
        if re.search(r'[\$\€\£\¥]', name):
            return False
        if re.search(r'\$\s*\d+(?:,\d+)?', name):
            return False
        if re.search(r'\b(message|call now|viber|whatsapp)\b', name, re.IGNORECASE):
            return False
        if '·' in name:
            return False
        
        # Digit/letter ratio
        digits = sum(1 for ch in name if ch.isdigit())
        letters = sum(1 for ch in name if ch.isalpha())
        if letters == 0 or (digits / max(1, letters + digits)) > 0.3:
            return False
        if len(name) > 100:
            return False
        
        letter_count = sum(1 for ch in name if ch.isalpha())
        if letter_count == 0:
            return False
        if re.match(r'^[\+\-\d\s]+$', name):
            return False
        
        return True

    def _extract_group_name(self, post):
        for a in post.select("a[href*='/groups/']"):
            href = a.get("href") or ""
            if "/groups/" not in href.lower():
                continue
            name = self._anchor_visible_name(a)
            if name and not name.lstrip().startswith("#"):
                return name
        return ""

    def _extract_author(self, post):
        # Group posts: author link is /groups/{group_id}/user/{user_id}/ — check first.
        for a in post.select("a[href*='/groups/'][href*='/user/']"):
            name = self._anchor_visible_name(a)
            if name:
                name = re.sub(r'\s+Shared with Public$', '', name, flags=re.IGNORECASE).strip()
            if self._is_valid_author_visible_name(name):
                return name

        # Comet/search cards: poster is often <a role="link" href="...profile.php?id=..."> not under h2/span.
        for a in post.select(
            "a[href*='profile.php'], a[href*='facebook.com/people/'], "
            "a[href^='/profile.php'], a[href^='/people/'], a[href*='/people/']"
        ):
            if not self._href_looks_like_actor_profile(a.get("href") or ""):
                continue
            name = self._anchor_visible_name(a)
            if name:
                # Remove trailing "Shared with Public" or similar
                name = re.sub(r'\s+Shared with Public$', '', name, flags=re.IGNORECASE).strip()
            if self._is_valid_author_visible_name(name):
                return name

        for sel in (
            "h2 a[role='link']",
            "h3 a[role='link']",
            "h4 a[role='link']",
            "h5 a[role='link']",
            "h2 a",
            "h3 a",
            "strong a[role='link']",
            "strong a",
            "span a[href*='facebook.com/profile']",
            "span a[href*='profile.php']",
        ):
            for a in post.select(sel):
                if not self._href_looks_like_actor_profile(a.get("href") or ""):
                    continue
                name = self._anchor_visible_name(a)
                if name:
                    name = re.sub(r'\s+Shared with Public$', '', name, flags=re.IGNORECASE).strip()
                if self._is_valid_author_visible_name(name):
                    return name

        for a in post.select("a[role='link']"):
            if not self._href_looks_like_actor_profile(a.get("href") or ""):
                continue
            name = self._anchor_visible_name(a)
            if name:
                name = re.sub(r'\s+Shared with Public$', '', name, flags=re.IGNORECASE).strip()
            if self._is_valid_author_visible_name(name):
                return name

        return ""

    def _author_from_join_group_text(self, text):
        """Parse ``Join <name> group`` promos from the same body string we persist (not soup-order)."""
        if not text:
            return ""
        last_ok = ""
        for match in re.finditer(
            r"\bJoin\s+(.+?)\s+group\b",
            text,
            re.IGNORECASE | re.DOTALL | re.UNICODE,
        ):
            candidate = match.group(1).strip()
            candidate = re.sub(r"[၊။\s]+$", "", candidate).strip()
            candidate = re.sub(r"[\u200b-\u200d\ufeff]", "", candidate).strip()
            if self._is_valid_author_visible_name(candidate):
                last_ok = candidate
        return last_ok

    def _author_from_post_footer_text(self, text):
        """When the poster link is missing, FB often still appends ``{Name}'s post`` to the card body."""
        if not text:
            return ""
        last = ""
        for m in re.finditer(r"([^'\n]{2,100})'s post\b", text, flags=re.IGNORECASE):
            last = m.group(1).strip()
        if not last:
            return ""
        last = " ".join(last.split())
        if "http" in last.casefold():
            return ""
        if not self._is_valid_author_visible_name(last):
            return ""
        return last

    def _author_from_text_follow_prefix(self, text):
        """
        Facebook page posts often begin with '<Page Name> Follow' (the Follow button
        bleeds into the card text).  Extract everything before that first ' Follow'.
        """
        if not text:
            return ""
        m = re.match(r"^(.+?)\s+[Ff]ollow\b", text)
        if not m:
            return ""
        candidate = m.group(1).strip()
        candidate = re.sub(r"[\u200b-\u200d\ufeff]", "", candidate).strip()
        if not candidate or "\n" in candidate:
            return ""
        if self._is_valid_author_visible_name(candidate):
            return candidate
        return ""

    _FB_CDN_MARKERS = (
        "fbcdn.net",
        "scontent",
        "fbsbx.com",
    )

    def _normalize_img_url(self, raw):
        if not raw:
            return ""
        first = raw.strip().split()[0]
        return html.unescape(first).strip()

    _IMAGE_URL_SKIP_SUBSTRINGS = (
        "rsrc.php",
        "emoji.php",
        "/images/emoji",
    )

    def _is_facebook_cdn_image_url(self, url):
        if not url or not url.startswith("http"):
            return False
        low = url.lower()
        if any(s in low for s in self._IMAGE_URL_SKIP_SUBSTRINGS):
            return False
        # Emoji / UI sprites; real uploads are almost always on scontent*.fbcdn.net.
        if "static.xx.fbcdn.net" in low:
            return False
        return any(m in low for m in self._FB_CDN_MARKERS)

    def _srcset_urls(self, srcset):
        if not srcset:
            return []
        out = []
        for part in srcset.split(","):
            chunk = part.strip()
            if not chunk:
                continue
            u = self._normalize_img_url(chunk.split()[0])
            if u:
                out.append(u)
        return out

    def _extract_image_urls(self, post):
        seen = set()
        ordered = []
        for img in post.select("img"):
            for attr in ("src", "data-src"):
                raw = img.get(attr)
                if not raw:
                    continue
                url = self._normalize_img_url(raw)
                if not self._is_facebook_cdn_image_url(url):
                    continue
                if url not in seen:
                    seen.add(url)
                    ordered.append(url)
            for u in self._srcset_urls(img.get("srcset") or ""):
                if self._is_facebook_cdn_image_url(u) and u not in seen:
                    seen.add(u)
                    ordered.append(u)
        return ordered

    def _format_unix_utime(self, raw):
        if not raw:
            return ""
        s = str(raw).strip()
        if not s.isdigit():
            return s
        try:
            ts = int(s)
            return datetime.fromtimestamp(ts).strftime("%A, %B %d, %Y at %I:%M %p")
        except (ValueError, OSError):
            return s

    def _extract_post_row(self, post):
        author = self._extract_author(post)
        group = self._extract_group_name(post)

        utime = ""
        if not utime:
            abbr = post.select_one("abbr[data-utime]")
            if abbr and abbr.get("data-utime"):
                utime = self._format_unix_utime(abbr.get("data-utime"))
        if not utime:
            t_el = post.select_one("time[datetime], time")
            if t_el:
                utime = (t_el.get("datetime") or t_el.get_text(" ", strip=True) or "").strip()
        if not utime:
            time_link = post.select_one("a[href*='/posts/'], a[href*='permalink.php']")
            if time_link:
                utime = (time_link.get_text(" ", strip=True) or "").strip()
        if utime and str(utime).strip().isdigit():
            utime = self._format_unix_utime(utime)

        text = self._post_body_text(post)

        if not text:
            return None
        if not (author or "").strip():
            author = self._author_from_text_follow_prefix(text)
        if not (author or "").strip():
            author = self._author_from_post_footer_text(text)
        if not (author or "").strip():
            author = self._author_from_join_group_text(text)
        images = self._extract_image_urls(post)
        return {
            "author": author,
            "group": group,
            "uTime": utime,
            "text": text,
            "images": images,
        }

    def _safe_get_card_element(self, idx, card_css):
        """Re‑fetch the card element at the given index; return None if not found."""
        try:
            cards = self.browser.find_elements(By.CSS_SELECTOR, card_css)
            if idx < len(cards):
                return cards[idx]
        except Exception:
            pass
        return None

    def _collect_from_url(self, url):
        """Collect up to ``self.depth`` unique posts; always use fresh card references."""
        self.browser.get(url)
        self._check_for_blocks()
        target = max(0, int(self.depth))
        card_css = "div[style*='border-radius'][style*='--card-corner-radius']"

        seen = self.seen_post_fingerprints
        processed_card_ids = set()       # track by a unique card identifier
        written = 0
        stagnant_scrolls = 0
        prev_card_count = 0
        max_stagnant = self._MAX_STAGNANT_SCROLLS
        if self.post_interval >= 15:
            max_stagnant += 10

        while written < target and stagnant_scrolls < max_stagnant and not self._session_expired():
            # --- 1. Get fresh card list ---
            cards = self.browser.find_elements(By.CSS_SELECTOR, card_css)
            current_card_count = len(cards)
            print(f"Pass: {current_card_count} post nodes visible, {written}/{target} collected — {url[:80]}...")

            # --- 2. Find first unprocessed card (by unique identifier) ---
            found_card = None
            found_idx = None
            card_identifier = None
            
            for idx, card_el in enumerate(cards):
                try:
                    # Create a unique identifier for this card using multiple attributes
                    # This is more reliable than just URL since some posts don't have permalinks
                    identifier_parts = []
                    
                    # Try to get post URL
                    try:
                        url_el = card_el.find_element(By.CSS_SELECTOR, "a[href*='/posts/'], a[href*='permalink.php']")
                        post_url = url_el.get_attribute("href") or ""
                        if post_url:
                            identifier_parts.append(post_url)
                    except:
                        pass
                    
                    # Try to get author name (skip photo links whose aria-label is "May be an image of…")
                    try:
                        for author_el in card_el.find_elements(
                            By.CSS_SELECTOR,
                            "a[href*='profile.php'], a[href*='/people/'], a[role='link'][href*='facebook.com']",
                        ):
                            author = author_el.text.strip() or author_el.get_attribute("aria-label") or ""
                            if author and self._is_valid_author_visible_name(author):
                                identifier_parts.append(author)
                                break
                    except Exception:
                        pass
                    
                    # Try to get a text snippet (first 100 chars)
                    try:
                        text_el = card_el.find_element(By.CSS_SELECTOR, "div[dir='auto']")
                        text_snippet = text_el.text[:100].strip()
                        if text_snippet:
                            identifier_parts.append(text_snippet)
                    except:
                        pass
                    
                    # Try to get image count or something unique
                    try:
                        img_count = len(card_el.find_elements(By.CSS_SELECTOR, "img[src*='fbcdn.net']"))
                        identifier_parts.append(f"img_{img_count}")
                    except:
                        pass
                    
                    # Create final identifier
                    if identifier_parts:
                        card_id = "|".join(identifier_parts)
                    else:
                        pagelet = card_el.get_attribute("data-pagelet") or ""
                        card_id = f"idx_{idx}_{hash(str(pagelet))}"
                    
                    if card_id not in processed_card_ids:
                        found_card = card_el
                        found_idx = idx
                        card_identifier = card_id
                        break
                        
                except StaleElementReferenceException:
                    continue
                except Exception:
                    continue

            if not found_card:
                # No new cards – scroll and continue
                if current_card_count > prev_card_count:
                    stagnant_scrolls = 0
                    print(f"  New cards detected ({current_card_count} > {prev_card_count}), resetting stagnation counter")
                else:
                    stagnant_scrolls += 1
                    print(f"  No new cards, stagnant_scrolls={stagnant_scrolls}/{max_stagnant}")
                    # Mid-stagnation refresh: mimic a user pressing F5 when feed looks stuck.
                    if stagnant_scrolls == 4:
                        print("  [stagnant] Refreshing page to shake loose new content...", flush=True)
                        self.browser.refresh()
                        self._human_pause(3.0, 5.0)
                        stagnant_scrolls = 0

                prev_card_count = current_card_count
                self._nudge_feed_for_more_cards(cards)
                self._check_for_blocks()
                continue

            # --- 3. Process the fresh card ---
            # Mark as processed immediately
            processed_card_ids.add(card_identifier)
            print(f"  Processing card {found_idx+1}/{current_card_count} (ID: {card_identifier[:50]}...)")

            # Scroll smoothly into view
            try:
                self.browser.execute_script(
                    "arguments[0].scrollIntoView({block: 'center', behavior: 'smooth'});",
                    found_card,
                )
                self._human_pause(1.0, 1.5)
            except Exception as e:
                print(f"  Scroll error: {e}")
                continue

            self._human_pause(1.0, 1.5)

            # --- Pre-check: fingerprint without hover/expand to skip already-saved posts early ---
            # This catches re-processed cards that appear after back-navigation (neutral page visit
            # or page refresh) whose card_identifier differs from the originally recorded one.
            try:
                pre_html = found_card.get_attribute("outerHTML") or ""
                if pre_html:
                    pre_soup = BeautifulSoup(pre_html, "lxml")
                    pre_div = pre_soup.find("div")
                    if pre_div:
                        pre_record = self._extract_post_row(pre_div)
                        if pre_record:
                            pre_record["text"] = _strip_facebook_ui_text(
                                pre_record["text"], pre_record.get("author")
                            )
                            pre_fp = utils.post_fingerprint(pre_record)
                            if pre_fp in seen:
                                print("  [pre-check] Already saved — skipping hover/expand.", flush=True)
                                continue
            except Exception as pre_err:
                print(f"  [pre-check] Error during pre-check (continuing): {pre_err}", flush=True)

            # Hover timestamp - get fresh reference each time
            print("Hovering post date (inside card)...", flush=True)
            
            # Define refetch function for stale handling
            def refetch_card():
                try:
                    fresh_cards = self.browser.find_elements(By.CSS_SELECTOR, card_css)
                    if found_idx is not None and found_idx < len(fresh_cards):
                        return fresh_cards[found_idx]
                except:
                    pass
                return None
            
            hover_result = self._hover_post_timestamp(
                found_card,
                seconds=8.0,
                card_refetch=refetch_card,
            )
            tooltip_time = hover_result.tooltip
            if hover_result.success:
                print(f"  [timestamp] resolved: {tooltip_time!r} (source='{hover_result.source}', attempts={hover_result.attempt_count})", flush=True)
            else:
                print("  [timestamp] could not resolve timestamp for this post", flush=True)

            self._human_pause(0.5, 0.8)

            # Expand "See more"
            print("Expanding see more (this card only)...", flush=True)
            self._expand_see_more(found_card)

            # Extract data - get fresh HTML to avoid stale issues
            try:
                # Re-fetch the card to ensure freshness
                fresh_card = refetch_card()
                if fresh_card:
                    html_snippet = fresh_card.get_attribute("outerHTML") or ""
                else:
                    html_snippet = found_card.get_attribute("outerHTML") or ""
            except StaleElementReferenceException:
                print("  Card became stale during extraction, skipping")
                continue
            except Exception as e:
                print(f"  Extraction error: {e}")
                continue

            if not html_snippet:
                continue
                
            soup = BeautifulSoup(html_snippet, "lxml")
            post = soup.find("div")
            if post is None:
                continue

            record = self._extract_post_row(post)
            if record is None:
                continue

            record["text"] = _strip_facebook_ui_text(
                record["text"], record.get("author")
            )
            record["uTime"] = tooltip_time
            if not record["text"]:
                print("  No text content, skipping")
                continue

            # Simulate reading the post before moving on.
            reading_time = min(8.0, len(record["text"]) * 0.04)
            self._human_pause(reading_time * 0.8, reading_time * 1.2)

            post_fingerprint = utils.post_fingerprint(record)
            if post_fingerprint in seen:
                print("  Duplicate post detected (already in posts.jsonl), skipping")
                continue
            seen.add(post_fingerprint)

            utils.append_post(self.out_file, record)
            written += 1
            preview = (record.get("author") or record.get("text") or "")[:60]
            print(f"  ✓ wrote #{written} {preview!r}", flush=True)

            # Post‑processing breather
            if written < target:
                print("Moving to next post...", flush=True)
                self._human_pause(2.0, 3.0)
                # Occasionally divert to a neutral page to vary the clickstream.
                if random.random() < 0.15:
                    self._visit_neutral_page()
            if written < target and self.post_interval > 0:
                print(f"  waiting {self.post_interval:g}s before next post...", flush=True)
                self._human_pause(self.post_interval, self.post_interval)

            # Reset stagnation counters because we successfully processed a card
            stagnant_scrolls = 0
            prev_card_count = current_card_count

        print(f"Done: {written} posts → {self.out_file}")

    def _visit_neutral_page(self):
        """Briefly visit the Facebook home page then return, diversifying the clickstream."""
        try:
            print("[neutral nav] Visiting home feed briefly...", flush=True)
            self.browser.get("https://www.facebook.com/")
            self._human_pause(3.0, 8.0)
            self.browser.back()
            self._human_pause(2.0, 4.0)
        except Exception as exc:
            print(f"[neutral nav] Error: {exc}", flush=True)

    def build_search_url(self, keyword):
        return FB_SEARCH_URL_TEMPLATE.format(query=quote_plus(keyword))

    def _initial_collect_url(self):
        """First page to open (for cookies / login); use search, not the FB home feed."""
        if self.keywords:
            return self.build_search_url(self.keywords[0])
        if self.urls:
            return self.urls[0]
        return "https://www.facebook.com/"

    def reset_session(self):
        """Reset the session start timer so a fresh max_session_minutes window begins."""
        self._session_start = time.time()
        print(
            f"[session] Timer reset. New limit: {self.max_session_minutes} min.",
            flush=True,
        )

    def collect(self):
        for keyword in self.keywords:
            if self._session_expired():
                break
            self._collect_from_url(self.build_search_url(keyword))
        for url in self.urls:
            if self._session_expired():
                break
            self._collect_from_url(url)

    def safe_find_element_by_id(self, elem_id):
        try:
            return self.browser.find_element(By.ID, elem_id)
        except NoSuchElementException:
            return None

    def safe_find_element_by_aria_label(self, elem_aria_label):
        try:
            return self.browser.find_element(By.XPATH, f"//*[@aria-label='{elem_aria_label}']")
        except NoSuchElementException:
            return None

    def safe_find_element_by_name(self, elem_name):
        try:
            return self.browser.find_element(By.NAME, elem_name)
        except NoSuchElementException:
            return None

    def is_authenticated(self):
        """Check if user is authenticated by looking for indicators of logged-in state."""
        try:
            # Check for presence of login form - if present, not authenticated
            login_elements = [
                "input[name='email']",
                "input[name='pass']",
                "#email",
                "#pass"
            ]
            
            for selector in login_elements:
                try:
                    elem = self.browser.find_element(By.CSS_SELECTOR, selector)
                    if elem and elem.is_displayed():
                        return False
                except:
                    pass
            
            # Check for authenticated indicators
            auth_indicators = [
                "[aria-label='Your profile']",
                "[aria-label='Account']",
                "div[role='navigation'] a[href*='/profile.php']",
                "div[data-pagelet='ProfileMenu']"
            ]
            
            for selector in auth_indicators:
                try:
                    elem = self.browser.find_element(By.CSS_SELECTOR, selector)
                    if elem and elem.is_displayed():
                        return True
                except:
                    pass
            
            # Check URL - if on facebook.com/home or feed pages, likely authenticated
            current_url = self.browser.current_url.lower()
            if "facebook.com/?sk=welcome" in current_url:
                return False
            if any(indicator in current_url for indicator in ["/home", "/feed", "facebook.com/?sk="]):
                return True
                
            return False
            
        except Exception:
            return False

    def load_saved_session(self):
        if not os.path.exists(self.session_file):
            return False

        try:
            with open(self.session_file, "r") as session_file:
                cookies = json.load(session_file)

            for cookie in cookies:
                # Selenium expects expiry to be integer.
                if "expiry" in cookie:
                    cookie["expiry"] = int(cookie["expiry"])
                self.browser.add_cookie(cookie)
            return True
        except Exception:
            return False

    def save_session(self):
        try:
            cookies = self.browser.get_cookies()
            with open(self.session_file, "w") as session_file:
                json.dump(cookies, session_file)
        except Exception:
            print("Warning: unable to persist login session.")

    def login(self, email=None, password=None):
        """Login to Facebook, reusing saved session if still valid."""
        try:
            start_url = self._initial_collect_url()
            
            # First, try to load existing session
            self.browser.get(start_url)
            self._human_pause(2, 2)
            self._check_for_blocks()
            
            if self.load_saved_session():
                # Session loaded, check if still authenticated
                self.browser.get(start_url)
                self._human_pause(2, 2)
                self._check_for_blocks()
                if self.is_authenticated():
                    print("✅ Using saved Facebook session (still valid).")
                    return
                else:
                    print("⚠️ Saved session expired, will log in again.")
                    self.browser.delete_all_cookies()
            
            # No valid session – proceed with fresh login
            login_url = "https://www.facebook.com/login.php"
            self.browser.get(login_url)
            self._human_pause(2, 2)
            self._check_for_blocks()
            
            if not email or not password:
                raise ValueError(
                    "No valid Facebook session and EMAIL/PASSWORD not set in .env"
                )
            
            # Find email field
            email_input = None
            for selector in ["#email", "input[name='email']", "input[type='text'][name='email']"]:
                try:
                    email_input = WebDriverWait(self.browser, 10).until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, selector))
                    )
                    if email_input:
                        break
                except:
                    continue
            
            if not email_input:
                raise Exception("Could not find email input field")
            
            email_input.clear()
            email_input.send_keys(email)
            
            # Find password field
            pass_input = None
            for selector in ["#pass", "input[name='pass']", "input[type='password'][name='pass']"]:
                try:
                    pass_input = self.browser.find_element(By.CSS_SELECTOR, selector)
                    if pass_input:
                        break
                except:
                    continue
            
            if not pass_input:
                raise Exception("Could not find password input field")
            
            pass_input.clear()
            pass_input.send_keys(password)
            
            # Click login button or submit
            login_button = None
            for selector in ["button[name='login']", "button[type='submit']", "div[aria-label='Log In']"]:
                try:
                    login_button = WebDriverWait(self.browser, 5).until(
                        EC.element_to_be_clickable((By.CSS_SELECTOR, selector))
                    )
                    if login_button:
                        break
                except:
                    continue
            
            if login_button:
                login_button.click()
            else:
                pass_input.submit()
            
            # Handle MFA
            self._human_pause(3, 3)
            mfa_inputs = []
            for selector in ["#approvals_code", "input[name='approvals_code']", "input[placeholder*='code']"]:
                try:
                    mfa_input = self.browser.find_element(By.CSS_SELECTOR, selector)
                    if mfa_input and mfa_input.is_displayed():
                        mfa_inputs.append(mfa_input)
                except:
                    pass
            
            if mfa_inputs:
                mfa_code = input("Enter MFA code: ")
                for mfa_input in mfa_inputs:
                    mfa_input.send_keys(mfa_code)
                    break
                for selector in ["#checkpointSubmitButton", "button[type='submit']"]:
                    try:
                        submit_btn = self.browser.find_element(By.CSS_SELECTOR, selector)
                        if submit_btn and submit_btn.is_displayed():
                            submit_btn.click()
                            break
                    except:
                        pass
            
            # Handle checkpoint dialogs
            checkpoint_handled = 0
            while checkpoint_handled < 10:
                self._human_pause(2, 2)
                # Click "Not Now" or "Skip" if present
                for xpath in ["//button[contains(text(), 'Not Now')]", "//button[contains(text(), 'Skip')]"]:
                    try:
                        btn = self.browser.find_element(By.XPATH, xpath)
                        if btn and btn.is_displayed():
                            btn.click()
                            checkpoint_handled += 1
                            self._human_pause(1, 1)
                            break
                    except:
                        pass
                # Click continue/submit
                for selector in ["#checkpointSubmitButton", "button[type='submit']"]:
                    try:
                        btn = self.browser.find_element(By.CSS_SELECTOR, selector)
                        if btn and btn.is_displayed():
                            btn.click()
                            checkpoint_handled += 1
                            self._human_pause(2, 2)
                            break
                    except:
                        pass
                if self.is_authenticated():
                    break
            
            # Wait for final authentication
            WebDriverWait(self.browser, 30).until(lambda d: self.is_authenticated())
            self.save_session()
            print("✅ New login successful, session saved.")
            
            # Navigate to start URL
            self.browser.get(start_url)
            self._human_pause(2, 2)
            
        except Exception as e:
            print(f"Login error: {e}")
            try:
                self.browser.save_screenshot("login_error.png")
                print("Screenshot saved as login_error.png")
            except:
                pass
            exit()