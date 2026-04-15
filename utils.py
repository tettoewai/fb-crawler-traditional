import json
import re


def init_posts_file(filename):
    """Ensure output file exists without truncating existing JSONL content."""
    with open(filename, "a", encoding="utf-8"):
        pass


def strip(string):
    if not string:
        return ""

    # Normalize whitespace; keep hashtags, emoji, and Myanmar text as-is.
    return " ".join(string.split())


def strip_author_artifacts_from_text(text, author):
    """
    Remove author-prefixed Follow bleed and trailing ``{author}'s post <token>`` from FB cards.
    Apostrophe may be ASCII (') or Unicode (\\u2019, \\u2018). Used for saved text and fingerprints.
    """
    text = strip(text or "")
    author = strip(author or "")
    if not author or not text:
        return text
    # Remove "Author follow" at the beginning
    text = re.sub(
        r"^\s*" + re.escape(author) + r"\s+follow\b\s*",
        "",
        text,
        count=1,
        flags=re.IGNORECASE,
    )
    apos = r"(?:'|\u2019|\u2018)"
    # Remove trailing "{author}'s post <random token>" (inline)
    text = re.sub(
        r"\s+" + re.escape(author) + apos + r"s post\s+\S+(\s*|$)",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # Also handle case where the token is on its own line (e.g., after newline)
    text = re.sub(
        r"\n\s*" + re.escape(author) + apos + r"s post\s+\S+(\s*|$)",
        "",
        text,
        flags=re.IGNORECASE,
    )
    return strip(text)


# Regex to extract the stable numeric triple from Facebook CDN image URLs
_IMAGE_ID_RE = re.compile(r'/(\d+_\d+_\d+_n\.jpg)')


def _image_url_identity_for_fingerprint(url):
    """
    Return stable image identifier (the numeric triple) or empty string.
    CDN hostnames and query parameters vary; the core filename does not.
    """
    if not url or not isinstance(url, str):
        return ""
    match = _IMAGE_ID_RE.search(url)
    if match:
        return match.group(1)
    # Fallback: remove query string and keep whole path (old behaviour)
    return url.split('?', 1)[0].strip()


def append_post(filename, post):
    """Append one post as a single JSON line (immediate flush)."""
    line = json.dumps(post, ensure_ascii=False) + "\n"
    with open(filename, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()


def post_fingerprint(post):
    """Stable fingerprint used for cross-run de-duplication."""
    if not isinstance(post, dict):
        return ""
    author = strip(post.get("author", ""))
    group = strip(post.get("group", ""))
    text = strip_author_artifacts_from_text(strip(post.get("text", "")), author)
    images = tuple(
        _image_url_identity_for_fingerprint(u) for u in (post.get("images") or [])
    )
    # Keep uTime out of fingerprint because the same post can be scraped with or without resolved hover time.
    return json.dumps(
        {
            "author": author,
            "group": group,
            "text": text,
            "images": images,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def load_existing_post_fingerprints(filename):
    """Load fingerprints from an existing JSONL file for de-dup across runs."""
    fingerprints = set()
    try:
        with open(filename, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line:
                    continue
                try:
                    post = json.loads(line)
                except json.JSONDecodeError:
                    continue
                fp = post_fingerprint(post)
                if fp:
                    fingerprints.add(fp)
    except FileNotFoundError:
        return set()
    return fingerprints