"""
Fetcher module for ai_news_agent.
Handles RSS feed parsing, HTML sanitization, relevance scoring,
and SQLite persistence to prevent posting duplicate news.
"""

import hashlib
import logging
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple, Union
from bs4 import BeautifulSoup
import feedparser
import requests

from config import AI_RSS_FEEDS, DB_PATH, MAX_ARTICLE_AGE_HOURS

logger = logging.getLogger(__name__)

# Successful parses are reused briefly so dashboard polls do not re-hit every feed.
# Failures are cached longer and logged at most once per hour per URL.
_FEED_CACHE: dict = {}
_FEED_WARNED_AT: dict = {}
_FEED_OK_TTL_SECONDS = 10 * 60
_FEED_FAIL_TTL_SECONDS = 15 * 60
_FEED_WARN_COOLDOWN_SECONDS = 60 * 60
_BARE_AMPERSAND_RE = re.compile(
    r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)"
)


def _warn_feed_once(feed_name: str, feed_url: str, message: str) -> None:
    """Logs a feed failure at most once per hour. Repeats stay at debug level."""
    now = time.time()
    last = _FEED_WARNED_AT.get(feed_url, 0)
    if now - last < _FEED_WARN_COOLDOWN_SECONDS:
        logger.debug("Feed %s skipped: %s", feed_name, message)
        return
    _FEED_WARNED_AT[feed_url] = now
    logger.warning("Feed %s skipped: %s", feed_name, message)


def _is_html_payload(content: bytes, content_type: str) -> bool:
    """True when a host returned a web page (bot wall, 429) instead of RSS/Atom."""
    ctype = (content_type or "").lower()
    if "html" in ctype and "xml" not in ctype and "rss" not in ctype and "atom" not in ctype:
        return True
    head = content.lstrip()[:120].lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html")


def _parse_feed_bytes(content: bytes):
    """Parses feed bytes, then retries once after escaping bare ampersands."""
    parsed = feedparser.parse(content)
    if parsed.entries or not parsed.bozo:
        return parsed
    try:
        repaired = _BARE_AMPERSAND_RE.sub("&amp;", content.decode("utf-8", errors="replace"))
        repaired_parsed = feedparser.parse(repaired)
        if repaired_parsed.entries:
            return repaired_parsed
    except Exception:
        pass
    return parsed


def load_parsed_feed(feed_url: str) -> Tuple[str, Union[object, str]]:
    """
    Downloads one feed and returns ("ok", parsed) or ("fail", reason).
    HTML checkpoints and HTTP errors are not passed to the XML parser.
    """
    now = time.time()
    cached = _FEED_CACHE.get(feed_url)
    if cached:
        cached_at, kind, payload = cached
        ttl = _FEED_OK_TTL_SECONDS if kind == "ok" else _FEED_FAIL_TTL_SECONDS
        if now - cached_at < ttl:
            return kind, payload

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        ),
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }
    try:
        resp = requests.get(feed_url, headers=headers, timeout=20, allow_redirects=True)
    except requests.RequestException as exc:
        message = f"request failed ({exc.__class__.__name__})"
        _FEED_CACHE[feed_url] = (now, "fail", message)
        return "fail", message

    content = resp.content or b""
    content_type = resp.headers.get("Content-Type", "")
    if resp.status_code >= 400 or _is_html_payload(content, content_type):
        message = f"HTTP {resp.status_code} returned HTML instead of a feed"
        _FEED_CACHE[feed_url] = (now, "fail", message)
        return "fail", message

    parsed = _parse_feed_bytes(content)
    if getattr(parsed, "bozo", False) and not parsed.entries:
        message = str(parsed.bozo_exception)
        _FEED_CACHE[feed_url] = (now, "fail", message)
        return "fail", message

    _FEED_CACHE[feed_url] = (now, "ok", parsed)
    return "ok", parsed


# Keywords for detecting and scoring high-impact AI topics
AI_KEYWORDS = [
    "artificial intelligence",
    "ai",
    "llm",
    "large language model",
    "agentic",
    "autonomous agent",
    "ai agent",
    "machine learning",
    "deep learning",
    "neural network",
    "openai",
    "chatgpt",
    "gpt-4",
    "gpt-5",
    "anthropic",
    "claude",
    "google gemini",
    "deepmind",
    "meta ai",
    "llama",
    "mistral",
    "nvidia",
    "inference",
    "fine-tuning",
    "transformer",
    "diffusion",
    "rag",
    "benchmark",
    "reasoning model",
    "open-source ai",
]

# Keywords for detecting FinTech & PropTech breakthroughs
FINTECH_PROPTECH_KEYWORDS = [
    "fintech",
    "proptech",
    "open banking",
    "digital banking",
    "digital bank",
    "payments",
    "payment gateway",
    "digital wallet",
    "bnpl",
    "buy now pay later",
    "sama",
    "saudi central bank",
    "real estate",
    "real estate tech",
    "property technology",
    "smart building",
    "smart cities",
    "tokenization",
    "fractional ownership",
    "digital escrow",
    "credit scoring",
    "automated valuation",
    "avm",
    "seed round",
    "funding round",
    "series a",
    "series b",
    "pre-seed",
    "venture capital",
    "fintech saudi",
]

# Priority geographic keywords for Saudi Arabia and the GCC
GCC_PRIORITY_KEYWORDS = [
    "saudi",
    "saudi arabia",
    "riyadh",
    "jeddah",
    "gcc",
    "gulf",
    "uae",
    "dubai",
    "abu dhabi",
    "qatar",
    "kuwait",
    "bahrain",
    "oman",
    "roshn",
    "neom",
    "red sea",
    "cityscape",
    "vision 2030",
]

# Keywords that indicate non-technical penny-stock clickbait
NEGATIVE_KEYWORDS = [
    "motley fool",
    "penny stock",
    "penny stocks",
    "day trading",
    "strong buy",
    "price target",
    "dividend yield",
    "berkshire",
    "10x stock",
    "top stock to buy",
]

# Technical, algorithmic, and financial architecture keywords
TECHNICAL_KEYWORDS = [
    "architecture",
    "api",
    "apis",
    "infrastructure",
    "pipeline",
    "transformer",
    "reasoning",
    "algorithm",
    "tensors",
    "vectors",
    "moe",
    "mixture of experts",
    "diffusion",
    "kv cache",
    "quantization",
    "tokens",
    "mechanics",
    "latency",
    "throughput",
    "protocols",
    "consensus",
    "security",
]
DEEP_MANIM_KEYWORDS = TECHNICAL_KEYWORDS


@dataclass
class Article:
    """Represents a sanitized news article."""
    id: str
    title: str
    link: str
    summary: str
    published_at: str
    source: str
    relevance_score: int = 0


def init_db(db_path: Path = DB_PATH) -> None:
    """Initializes the SQLite database table for tracking posted news."""
    conn = sqlite3.connect(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS posted_news (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                published_at TEXT
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def is_already_posted(article_id: str, db_path: Path = DB_PATH) -> bool:
    """Checks whether an article ID has already been recorded in SQLite."""
    conn = sqlite3.connect(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM posted_news WHERE id = ?", (article_id,))
        return cursor.fetchone() is not None
    finally:
        conn.close()


def mark_as_posted(article_id: str, title: str, published_at: str, db_path: Path = DB_PATH) -> None:
    """Marks an article as posted in the SQLite database to avoid duplicates."""
    conn = sqlite3.connect(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR REPLACE INTO posted_news (id, title, published_at)
            VALUES (?, ?, ?)
            """,
            (article_id, title, published_at),
        )
        conn.commit()
    finally:
        conn.close()
    logger.info("Marked article '%s' (%s) as posted in SQLite.", title, article_id)


def clean_html(raw_html: str) -> str:
    """Strips HTML tags and normalizes whitespace using BeautifulSoup."""
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    # Remove script and style elements
    for script in soup(["script", "style"]):
        script.extract()
    text = soup.get_text(separator=" ", strip=True)
    # Filter common RSS boilerplates
    boilerplates = [
        "The post appeared first on",
        "appeared first on TechCrunch",
        "appeared first on VentureBeat",
    ]
    for bp in boilerplates:
        if bp in text:
            text = text.split(bp)[0].strip()
    return " ".join(text.split())


def calculate_relevance(title: str, summary: str) -> int:
    """
    Scores the relevance of an article across Saudi/GCC FinTech, PropTech, and AI topics.
    Gives priority weighting to Saudi Arabia and GCC market developments, open banking,
    proptech platforms, and technical architecture while eliminating spammy penny-stock noise.
    """
    title_lower = title.lower()
    summary_lower = summary.lower()
    full_text = f"{title_lower} {summary_lower}"

    # 1. Filter out spammy penny-stock clickbait
    for neg in NEGATIVE_KEYWORDS:
        pattern = r"\b" + re.escape(neg) + r"\b"
        if re.search(pattern, title_lower):
            return -100

    score = 0
    has_gcc = False
    has_fin_prop = False
    has_ai = False

    # 2. Check GCC & Saudi priority
    for kw in GCC_PRIORITY_KEYWORDS:
        pattern = r"\b" + re.escape(kw) + r"\b"
        if re.search(pattern, title_lower):
            score += 10
            has_gcc = True
        elif re.search(pattern, summary_lower):
            score += 5
            has_gcc = True

    # 3. Check FinTech & PropTech domain
    for kw in FINTECH_PROPTECH_KEYWORDS:
        pattern = r"\b" + re.escape(kw) + r"\b"
        if re.search(pattern, title_lower):
            score += 8
            has_fin_prop = True
        elif re.search(pattern, summary_lower):
            score += 4
            has_fin_prop = True

    # 4. Check AI topics
    for kw in AI_KEYWORDS:
        pattern = r"\b" + re.escape(kw) + r"\b"
        if re.search(pattern, title_lower):
            score += 5
            has_ai = True
        elif re.search(pattern, summary_lower):
            score += 2
            has_ai = True

    # 5. Technical architecture keywords
    for tech in TECHNICAL_KEYWORDS:
        pattern = r"\b" + re.escape(tech) + r"\b"
        if re.search(pattern, title_lower):
            score += 6
        elif re.search(pattern, summary_lower):
            score += 3

    # Synergy bonus: If Saudi/GCC intersects with FinTech, PropTech, or AI -> highest priority
    if has_gcc and (has_fin_prop or has_ai):
        score += 20

    return score


def _parse_published_timestamp(entry: dict, pub_date_str: str = "") -> float:
    """Extracts a Unix timestamp from entry date fields or string for chronological sorting."""
    if hasattr(entry, "published_parsed") and entry.published_parsed:
        try:
            return time.mktime(entry.published_parsed)
        except Exception:
            pass
    if hasattr(entry, "updated_parsed") and entry.updated_parsed:
        try:
            return time.mktime(entry.updated_parsed)
        except Exception:
            pass
    if pub_date_str:
        try:
            import email.utils
            dt = email.utils.parsedate_to_datetime(pub_date_str)
            return dt.timestamp()
        except Exception:
            pass
        try:
            from dateutil import parser as dt_parser
            dt = dt_parser.parse(pub_date_str)
            return dt.timestamp()
        except Exception:
            pass
    return 0.0


def fetch_unread_articles(feeds: Optional[List[dict]] = None, db_path: Path = DB_PATH) -> List[Article]:
    """
    Scrapes all configured feeds, cleans content, filters out already posted items,
    and returns a list of unread Article objects sorted by relevance and recency.
    """
    init_db(db_path)
    active_feeds = feeds or AI_RSS_FEEDS
    candidates: List[Article] = []

    for feed_info in active_feeds:
        feed_name = feed_info.get("name", "Unknown Feed")
        feed_url = feed_info.get("url", "")
        logger.info("Parsing feed: %s (%s)", feed_name, feed_url)

        try:
            kind, payload = load_parsed_feed(feed_url)
            if kind != "ok":
                _warn_feed_once(feed_name, feed_url, str(payload))
                continue
            parsed = payload

            for entry in parsed.entries:
                title = clean_html(getattr(entry, "title", "")).strip()
                if not title:
                    continue

                link = getattr(entry, "link", "").strip()

                # Determine unique identifier: link or entry ID or hash of title
                raw_id = getattr(entry, "id", None) or link or title
                article_id = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()

                if is_already_posted(article_id, db_path):
                    continue

                # Clean summary / description
                raw_summary = (
                    getattr(entry, "summary", "")
                    or getattr(entry, "description", "")
                    or ""
                )
                summary = clean_html(raw_summary).strip()

                # Published date string
                pub_date = (
                    getattr(entry, "published", "")
                    or getattr(entry, "updated", "")
                    or datetime.now(timezone.utc).isoformat()
                )

                pub_timestamp = _parse_published_timestamp(entry, pub_date)
                now_ts = time.time()

                # STRICT RECENCY FILTER: Discard any news older than MAX_ARTICLE_AGE_HOURS (e.g. 48 hours)
                if pub_timestamp > 0:
                    age_hours = (now_ts - pub_timestamp) / 3600.0
                    if age_hours > MAX_ARTICLE_AGE_HOURS:
                        logger.debug("Discarding stale article (%.1f hrs old > %d hrs limit): '%s'", age_hours, MAX_ARTICLE_AGE_HOURS, title)
                        continue
                    # Extra priority bonus for fresh news published today / yesterday
                    recency_bonus = 60 if age_hours <= 12 else (35 if age_hours <= 24 else 10)
                else:
                    age_hours = 24.0
                    recency_bonus = 0

                relevance = calculate_relevance(title, summary)
                # Filter out articles with zero AI/FinTech/PropTech relevance
                if relevance <= 0:
                    continue

                article = Article(
                    id=article_id,
                    title=title,
                    link=link,
                    summary=summary,
                    published_at=pub_date,
                    source=feed_name,
                    relevance_score=(relevance * 1000) + (recency_bonus * 1000) + (int((pub_timestamp - 1_700_000_000) / 1800) if pub_timestamp > 0 else 0),
                )
                candidates.append(article)

        except Exception as e:
            logger.error("Failed to parse feed %s: %s", feed_name, str(e), exc_info=True)

    # Sort descending by relevance score (which factors in recency)
    candidates.sort(key=lambda a: a.relevance_score, reverse=True)
    return candidates


def enrich_article_content(article: Article) -> Article:
    """
    Fetches the full web page text if the RSS summary is brief (< 500 chars)
    to give Gemini deep technical context for comprehensive LinkedIn breakdowns.
    """
    if not article.link:
        return article

    if len(article.summary) >= 600:
        return article

    try:
        import requests
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        resp = requests.get(article.link, headers=headers, timeout=8)
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "html.parser")
            for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
                tag.decompose()

            main_container = (
                soup.find("article")
                or soup.find("main")
                or soup.find("div", class_=re.compile(r"article|content|post-body|entry-content", re.I))
                or soup
            )
            paragraphs = main_container.find_all("p")
            text_chunks = [p.get_text().strip() for p in paragraphs if len(p.get_text().strip()) > 35]
            if text_chunks:
                full_body = " ".join(text_chunks[:12])
                if len(full_body) > len(article.summary):
                    article.summary = full_body[:3500]
                    logger.info("Enriched article content for '%s' (%d characters extracted)", article.title, len(article.summary))
    except Exception as e:
        logger.debug("Could not enrich article content for %s: %s", article.link, e)

    return article


def get_latest_unread_article(feeds: Optional[List[dict]] = None, db_path: Path = DB_PATH) -> Optional[Article]:
    """
    Fetches the highest-relevance unread article and enriches it with full body text.
    Does NOT mark it as posted yet (orchestrator should mark it upon successful delivery).
    """
    unread = fetch_unread_articles(feeds=feeds, db_path=db_path)
    if not unread:
        logger.info("No new unread AI articles found across all feeds.")
        return None

    selected = unread[0]
    # Enrich with full web page context
    selected = enrich_article_content(selected)
    logger.info(
        "Selected article: '%s' from %s (Score: %d, Summary len: %d)",
        selected.title,
        selected.source,
        selected.relevance_score,
        len(selected.summary),
    )
    return selected

