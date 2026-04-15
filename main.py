#! /usr/bin/env python3

import argparse
import time
from scraper import CollectPosts
from settings import EMAIL, PASSWORD, FB_SEARCH_KEYWORDS

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description='Non API public FB miner')

    parser.add_argument(
        "-d",
        "--depth",
        dest="depth",
        default=3,
        type=int,
        help="Maximum number of unique posts to collect per keyword (scrolls only until this count or the feed stops loading).",
    )
    parser.add_argument(
        "--post-interval",
        dest="post_interval",
        default=45.0,
        type=float,
        help="Seconds to pause after each saved post while still below --depth (0 to disable). Default: 45.",
    )
    parser.add_argument(
        "--max-session-minutes",
        dest="max_session_minutes",
        default=60,
        type=int,
        help="Maximum number of minutes to scrape before stopping (safety limit). Default: 60.",
    )
    parser.add_argument(
        "--break-minutes",
        dest="break_minutes",
        default=0,
        type=int,
        help=(
            "Minutes to sleep between sessions when the time limit is reached. "
            "Set to a value >0 to loop indefinitely (sleep → reset → scrape again). "
            "Default: 0 (single run, no loop)."
        ),
    )
    parser.add_argument(
        "--url",
        dest="urls",
        action="append",
        default=[],
        metavar="URL",
        help=(
            "Scrape a specific Facebook URL directly (e.g. a group, page, or search URL). "
            "Can be repeated to scrape multiple URLs. "
            "Used in addition to any keywords configured in .env."
        ),
    )

    args = parser.parse_args()

    if not FB_SEARCH_KEYWORDS and not args.urls:
        raise Exception(
            "Nothing to scrape. Either set FB_SEARCH_KEYWORDS in .env or pass --url <url>.")

    # When explicit URLs are given, skip keyword-based scraping entirely.
    keywords_to_use = [] if args.urls else FB_SEARCH_KEYWORDS

    # Initialize the collector
    collector = CollectPosts(
        keywords=keywords_to_use,
        urls=args.urls,
        depth=args.depth,
        post_interval=args.post_interval,
        max_session_minutes=args.max_session_minutes,
    )

    collector.login(EMAIL, PASSWORD)

    session_num = 0
    while True:
        session_num += 1
        print(f"[main] ── Session #{session_num} starting ──", flush=True)
        collector.collect()
        print(f"[main] ── Session #{session_num} complete ──", flush=True)

        if args.break_minutes <= 0:
            break

        print(
            f"[main] Sleeping {args.break_minutes} min before next session "
            f"(Ctrl-C to stop)...",
            flush=True,
        )
        try:
            time.sleep(args.break_minutes * 60)
        except KeyboardInterrupt:
            print("\n[main] Interrupted during break. Exiting.", flush=True)
            break

        collector.reset_session()
        # Re-verify the Facebook session is still valid before scraping again.
        collector.login(EMAIL, PASSWORD)

    print("[main] Done.", flush=True)