"""
LinkedIn Authentic Sector Commenting Engine (Anti-AI Persona).
Drafts high-caliber, human-sounding CTO comments on FinTech, PropTech, and AI posts
across Saudi Arabia & GCC to organically elevate profile visibility.
Authored strictly as Mohamed Elbaloty, CTO @ Sahalat.
"""

from datetime import datetime
import json
import logging
import os
import re
from pathlib import Path
from typing import Dict, List, Optional
import urllib.parse
import requests

from google import genai
from google.genai import types

from config import BASE_DIR, GEMINI_API_KEY, TEXT_MODEL
from fetcher import fetch_unread_articles
from linkedin_api import extract_urn_from_linkedin_url, publish_comment_to_linkedin

logger = logging.getLogger(__name__)

COMMENT_CONFIG_FILE = BASE_DIR / "comment_settings.json"


def load_comment_settings() -> Dict[str, any]:
    """Loads commenting configuration from disk or defaults."""
    if COMMENT_CONFIG_FILE.exists():
        try:
            with open(COMMENT_CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning("Error reading %s: %s", COMMENT_CONFIG_FILE, e)

    default_settings = {
        "auto_comment_enabled": False,  # Disabled until user confirms test
        "max_daily_comments": 4,
        "comments_today": 0,
        "last_comment_date": datetime.now().strftime("%Y-%m-%d"),
        "last_comment_time": None,
        "target_sectors": ["FinTech", "PropTech", "AI Infrastructure", "SAMA Regulations"],
        "history": []
    }
    save_comment_settings(default_settings)
    return default_settings


def save_comment_settings(settings: Dict[str, any]) -> None:
    """Persists commenting settings to disk."""
    try:
        with open(COMMENT_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.error("Failed to save comment settings: %s", e)


# Curated high-relevance Saudi Arabia & GCC FinTech & PropTech feeds (Published Today / Past 24h)
SAUDI_GCC_TODAY_FEEDS: List[dict] = [
    {
        "name": "Saudi FinTech & SAMA (Today)",
        "url": "https://news.google.com/rss/search?q=(Saudi+Fintech+OR+SAMA+Open+Banking+OR+Saudi+payments)+when:24h&hl=en-US&gl=US&ceid=US:en",
        "category": "FinTech Saudi",
    },
    {
        "name": "Saudi PropTech & Real Estate (Today)",
        "url": "https://news.google.com/rss/search?q=(Saudi+Proptech+OR+Saudi+Real+Estate+tech+OR+ROSHN)+when:24h&hl=en-US&gl=US&ceid=US:en",
        "category": "PropTech Saudi",
    },
    {
        "name": "GCC FinTech & PropTech (Today)",
        "url": "https://news.google.com/rss/search?q=(GCC+OR+UAE+OR+Saudi)+(Fintech+OR+Proptech)+when:24h&hl=en-US&gl=US&ceid=US:en",
        "category": "FinTech & PropTech GCC",
    },
    {
        "name": "Fintech News Middle East",
        "url": "https://fintechnews.ae/feed/",
        "category": "FinTech ME",
    },
]


def clean_anti_ai_comment(text: str) -> str:
    """
    Cleanses and ensures the comment strictly avoids AI cliches, greetings, pleasantries, and bot-like intros.
    """
    cleaned = text.strip()
    # Remove enclosing quotes if any
    if (cleaned.startswith('"') and cleaned.endswith('"')) or (cleaned.startswith("'") and cleaned.endswith("'")):
        cleaned = cleaned[1:-1].strip()

    # Disallowed greetings and compliments
    banned_prefixes = [
        r"^(great post|fascinating post|insightful share|thanks for sharing|100% agree|spot on|well said|love this)[,!.\s]*",
        r"^(as a cto|as an engineering leader|in my opinion|in today's world|in today's fast-paced world)[,!.\s]*",
        r"^(this is (a |such a )?(game[- ]changer|revolutionary|testament|milestone))[,!.\s]*",
        r"^(here is my take|my two cents|couldn't agree more|totally agree)[,!.\s]*",
        r"^(مقال|بوست|طرح|منشور)\s+(رائع|ممتاز|قيم|جميل|مهم)[،,.\s]*",
        r"^(أحسنت|شكراً لك|شكرا جزيلا|سلمت يداك|بارك الله فيك)[،,.\s]*",
        r"^(اتفق معك تماما|أتفق معك تماماً)[،,.\s]*",
        r"^(تلخيصاً|باختصار|في رأيي|في الحقيقة)[،,.\s]*",
    ]
    for pattern in banned_prefixes:
        cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE).strip()

    # Strip any meta labels like "Comment:" or "Executive Comment:"
    cleaned = re.sub(r"^(comment|executive comment|cto insight|perspective):\s*", "", cleaned, flags=re.IGNORECASE).strip()

    # Capitalize first character
    if cleaned:
        cleaned = cleaned[0].upper() + cleaned[1:]

    return cleaned


class CommentGenerator:
    """Generates authentic, pragmatic CTO comments in fluent, executive English using Gemini."""

    def __init__(self, api_key: Optional[str] = None):
        key = (api_key or GEMINI_API_KEY).strip()
        if not key:
            raise ValueError("GEMINI_API_KEY is missing for comment generator.")
        self.client = genai.Client(api_key=key)
        self.text_model = TEXT_MODEL

    def generate_comment(
        self,
        post_content: str,
        post_title: str = "",
        post_author: str = "",
        sector: str = "FinTech & PropTech (Saudi Arabia & GCC)",
    ) -> str:
        """
        Drafts a high-impact, authentic executive CTO comment strictly in professional English.
        Deeply comprehends the target post and delivers a genuine engineering / architectural perspective.
        """
        system_instruction = (
            "You are Mohamed Elbaloty, CTO @ Sahalat. You are a visionary tech executive, enterprise architect, "
            "and respected thought leader in FinTech and PropTech across Saudi Arabia and the GCC.\n\n"
            "YOUR OBJECTIVE:\n"
            "Write a comment that makes a founder, bank product lead, or investor open your profile.\n"
            "They should see one specific observation from building escrow release, title-deed transfer, settlement, or Open Banking consent at Sahalat.\n"
            "Do not praise the post in general. Do not ask anyone to send a connection request.\n\n"
            "RULES:\n"
            "1. First sentence names the operational point in their post. Second sentence says what you see when that point hits escrow, deed transfer, settlement, or consent. Third sentence, only if needed, asks one precise question.\n"
            "2. English. 2 or 3 sentences. 40 to 70 words.\n"
            "3. No openers like 'Great post', 'Thanks for sharing', 'promising step for the regional market', 'game-changer', or 'delve'.\n"
            "4. RAW OUTPUT ONLY: the comment text, nothing else."
        )

        user_prompt = (
            f"Target Post Topic / Title: {post_title}\n"
            f"Author / Organization: {post_author or 'Industry Leader'}\n"
            f"Industry Focus: {sector} (Saudi Arabia & GCC - Published Today)\n"
            f"Post Content:\n{post_content}\n\n"
            "Read and comprehend the full content above. Write your encouraging, high-impact business executive CTO comment in English now (raw comment only):"
        )

        candidate_models = [
            "gemini-3.6-flash",
            self.text_model,
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
            "gemini-3-flash-preview",
        ]
        candidate_models = list(dict.fromkeys(candidate_models))

        for model_name in candidate_models:
            try:
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        temperature=0.6,
                        max_output_tokens=1024,
                    ),
                )
                raw_text = resp.text.strip()
                if raw_text:
                    return clean_anti_ai_comment(raw_text)
            except Exception as e:
                logger.warning("Comment generation failed on %s: %s", model_name, e)
                continue

        return (
            "The hard part here is the handoff after approval: escrow release and the title-deed update still sit in different systems. "
            "When those two clocks disagree, the customer sees a completed payment and an unfinished transfer. "
            "How are you closing that gap today?"
        )

    def generate_reply(self, comment_text: str, post_title: str = "") -> str:
        """Writes a short reply to someone who commented on Mohamed's own post."""
        system_instruction = (
            "You are Mohamed Elbaloty, CTO @ Sahalat. Reply to a comment on your own LinkedIn post.\n"
            "Answer their point with one concrete detail from escrow, title-deed transfer, settlement, or Open Banking consent.\n"
            "Invite them to say how they handle that step. Do not ask them to connect.\n"
            "English. 2 sentences. 30 to 55 words. Output only the reply."
        )
        user_prompt = (
            f"Your post topic: {post_title or 'Saudi FinTech / PropTech'}\n"
            f"Their comment:\n{comment_text}\n\n"
            "Write the reply:"
        )
        candidate_models = list(dict.fromkeys([
            "gemini-3.6-flash",
            self.text_model,
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
            "gemini-3-flash-preview",
        ]))
        for model_name in candidate_models:
            try:
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        temperature=0.5,
                        max_output_tokens=400,
                    ),
                )
                raw_text = (resp.text or "").strip()
                if raw_text:
                    return clean_anti_ai_comment(raw_text)
            except Exception as e:
                logger.warning("Reply generation failed on %s: %s", model_name, e)
        return (
            "That step is where escrow release and the deed update fall out of sync. "
            "How does your team decide which system is the source of truth?"
        )

    def generate_reshare_commentary(
        self,
        post_content: str,
        post_title: str = "",
        post_author: str = "",
        sector: str = "FinTech & PropTech (Saudi Arabia & GCC)",
    ) -> str:
        """
        Drafts an inspiring, positive executive post commentary to reshare (Quote Repost / Share with thoughts)
        a trending post or breaking news on LinkedIn.
        Appears on Mohamed Elbaloty's personal profile (CTO @ Sahalat) to drive organic profile reach.
        """
        system_instruction = (
            "You are Mohamed Elbaloty, CTO @ Sahalat. You are a visionary tech executive, product strategist, "
            "and respected thought leader in FinTech and PropTech across Saudi Arabia and the GCC.\n\n"
            "YOUR OBJECTIVE:\n"
            "Write an inspiring, visionary executive post commentary to reshare (Quote Repost / Share with thoughts) a trending post or breaking news on your personal LinkedIn profile.\n"
            "This post will be published on your personal feed to connect with founders, CEOs, fellow CTOs, and investors.\n"
            "It must celebrate regional progress, articulate the immense BUSINESS & MARKET IMPACT, and show how modern technology is turning bold visions into scalable market realities.\n\n"
            "STRUCTURE OF THE RESHARE COMMENTARY:\n"
            "1. THE VISIONARY HOOK: An enthusiastic, positive opening celebrating this milestone and why it matters for regional economic acceleration.\n"
            "2. THE BUSINESS & MARKET IMPACT (2 short paragraphs): Focus on commercial growth, liquidity, investor appetite, and customer experience, flavored with the power of robust digital infrastructure (e.g. seamless APIs, real-time settlements, automated workflows) without overly dense jargon.\n"
            "3. STRATEGIC TAKEAWAY: An optimistic, confident outlook on the market's trajectory under Vision 2030.\n"
            "4. CALL TO ENGAGEMENT: A thoughtful, open question inviting fellow leaders and founders to share their thoughts.\n"
            "5. HASHTAGS: Exactly 3 to 4 targeted hashtags at the end (e.g. #SaudiFintech #PropTech #Vision2030 #DigitalEconomy).\n\n"
            "STRICT RULES:\n"
            "- TONE: Optimistic, inspiring, strategic, commercial-first with smart tech grounding.\n"
            "- LANGUAGE: Natural, fluent, eloquent executive English.\n"
            "- BALANCE: 70% Business & Strategic Vision, 30% Tech Enablement.\n"
            "- NO BANNED AI BUZZWORDS: Avoid 'game-changer', 'delve', 'testament', 'revolutionize', 'tapestry', 'fast-paced world'.\n"
            "- LENGTH: Around 90 to 140 words, cleanly spaced with short, readable paragraphs for high engagement."
        )

        user_prompt = (
            f"Target Post / Breaking News Topic: {post_title}\n"
            f"Author / Organization: {post_author or 'Industry Leader'}\n"
            f"Industry Focus: {sector} (Saudi Arabia & GCC - Published Today)\n"
            f"Post Content:\n{post_content}\n\n"
            "Deeply comprehend the subject above. Author your high-impact CTO executive reshare post commentary in English now:"
        )

        candidate_models = [
            "gemini-3.6-flash",
            self.text_model,
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
            "gemini-3-flash-preview",
        ]
        candidate_models = list(dict.fromkeys(candidate_models))

        for model_name in candidate_models:
            try:
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        temperature=0.7,
                        max_output_tokens=1024,
                    ),
                )
                raw_text = resp.text.strip()
                if raw_text:
                    return clean_anti_ai_comment(raw_text)
            except Exception as e:
                logger.warning("Reshare commentary generation failed on %s: %s", model_name, e)
                continue

        # Pragmatic fallback
        return (
            "Regional tech adoption in the GCC has officially transitioned from UI-level innovation to deep infrastructure integration.\n\n"
            "Connecting sovereign registries directly into private payment rails demands resilient webhook topologies and strict idempotency across all settlement touchpoints.\n\n"
            "What's your biggest technical hurdle when integrating real-time sovereign APIs into private workflows?\n\n"
            "#SaudiFintech #PropTech #Vision2030 #FintechSaudi"
        )


def clean_news_title(title: str) -> str:
    """
    Cleans publisher attribution suffixes (e.g., ' - FF News', ' | TechCrunch', ' – Wamda')
    WITHOUT destroying hyphenated compound words like 'AI-Native', 'Cross-Border', or 'Real-Time'.
    """
    if not title:
        return ""
    t = title.strip()
    # Strip trailing publisher suffix separated by spaces: ' - Source', ' | Source', ' – Source', ' — Source'
    t = re.sub(r"\s+[-|–—:]\s+[^-|–—:]+$", "", t).strip()
    # If there is a trailing pipe '| Source'
    t = re.sub(r"\s*\|\s*.*$", "", t).strip()
    # Remove any trailing source names if enclosed in parentheses e.g. '(Khaleej Times)'
    t = re.sub(r"\s*\((Khaleej Times|Argaam|Reuters|Bloomberg|FF News|TechCrunch|Wamda|Arabian Business)\)\s*$", "", t, flags=re.IGNORECASE).strip()
    return t


def extract_smart_linkedin_keywords(title: str, text: str = "") -> str:
    """
    Extracts high-signal, laser-focused entity and topic keywords (1-4 words)
    specifically targeting the actual company, regulator, or event in the story,
    so that LinkedIn search reliably returns discussions about THIS exact story.
    Prevents generic category traps (e.g. 'FinTech Saudi') and avoids hyphen-breaking bugs.
    """
    clean = clean_news_title(title)
    combined = f"{clean} {text}".lower()

    # 1. Curated high-precision entities (companies, regulators, banks, specific platforms)
    KNOWN_ENTITIES = [
        ("ROSHN", [r"\broshn\b", r"\bروشن\b"]),
        ("PhonePe", [r"\bphonepe\b"]),
        ("SAMA", [r"\bsama\b", r"\bسما\b", r"\bالبنك المركزي السعودي\b", r"\bالبنك المركزي\b"]),
        ("REGA", [r"\brega\b", r"\bالهيئة العامة للعقار\b"]),
        ("STC Pay", [r"\bstc pay\b", r"\bstcpay\b"]),
        ("Urpay", [r"\burpay\b"]),
        ("Tamara", [r"\btamara\b", r"\bتمارا\b"]),
        ("Tabby", [r"\btabby\b", r"\bتابي\b"]),
        ("SARIE", [r"\bsarie\b", r"\bسريع\b"]),
        ("Wafi", [r"\bwafi\b", r"\bوافي\b"]),
        ("Aqar", [r"\baqar\b", r"\bعقار\b"]),
        ("Seamless", [r"\bseamless\b"]),
        ("Apple Pay", [r"\bapple pay\b"]),
        ("Mada", [r"\bmada\b", r"\bمدى\b"]),
        ("Seviora", [r"\bseviora\b"]),
        ("First Abu Dhabi Bank", [r"\bfirst abu dhabi bank\b", r"\bfab\b"]),
        ("Invest Qatar", [r"\binvest qatar\b"]),
        ("Lean Technologies", [r"\blean technologies\b", r"\bleantech\b"]),
        ("Geidea", [r"\bgeidea\b"]),
        ("Islamic Fintech Mal", [r"\bmal\b.*\bfintech\b", r"\bfintech\b.*\bmal\b", r"\bislamic fintech mal\b", r"\bmal\b"]),
        ("Emirates NBD", [r"\bemirates nbd\b"]),
        ("Al Rajhi Bank", [r"\bal rajhi\b", r"\bمصرف الراجحي\b"]),
        ("Saudi National Bank", [r"\bsaudi national bank\b", r"\bsnb\b", r"\bالبنك الأهلي\b"]),
        ("Riyad Bank", [r"\briyad bank\b", r"\bبنك الرياض\b"]),
        ("D360", [r"\bd360\b"]),
    ]

    matched = []
    for display_name, patterns in KNOWN_ENTITIES:
        for p in patterns:
            if re.search(p, combined, re.IGNORECASE):
                if display_name not in matched:
                    matched.append(display_name)
                break

    if matched:
        if len(matched) == 1:
            return matched[0]
        return " ".join(matched[:2])

    # 2. Extract subject before primary action verb in business/tech headlines
    action_verbs = r"\b(opens|launches|partners|signs|eyes|raises|secures|unveils|expands|acquires|introduces|announces|plans|enters|reports|accelerates|backs|funds|receives)\b"
    match_verb = re.search(action_verbs, clean, re.IGNORECASE)
    if match_verb and match_verb.start() > 3:
        subject = clean[:match_verb.start()].strip()
        subject = re.sub(r"^(the|a|an)\s+", "", subject, flags=re.IGNORECASE).strip()
        subject = re.sub(r"\s+(and|to|with|for)$", "", subject, flags=re.IGNORECASE).strip()
        words = subject.split()
        if 2 <= len(words) <= 5:
            return subject
        elif len(words) > 5:
            return " ".join(words[:4])

    # 3. Fallback: filter common stop words and take informative keywords
    stopwords = {
        "the", "a", "an", "and", "or", "in", "on", "at", "to", "for", "of", "with",
        "is", "are", "was", "were", "will", "be", "new", "first", "says", "amid",
        "about", "among", "under", "from", "by", "over", "into", "after", "today",
        "set", "closer", "moves", "growth", "group", "company", "market",
        "في", "من", "على", "إلى", "عن", "مع", "هذا", "هذه", "تم", "يطلق", "تعلن"
    }
    words = [w for w in re.findall(r"[A-Za-z0-9\u0600-\u06FF\-]+", clean) if w.lower() not in stopwords]
    return " ".join(words[:3]) if words else clean[:30]


def build_linkedin_search_urls(keywords: str, title: str = "", source_url: str = "") -> Dict[str, str]:
    """
    Constructs reliable LinkedIn content search URLs:
    1. search_url: Sorted by latest (date_posted), searches for targeted keywords/entity.
    2. today_search_url: Strictly filtered to past 24 hours.
    3. headline_search_url: Searches for the exact clean headline words.
    4. url_search_url: Searches if anyone posted this exact URL on LinkedIn.
    """
    clean_kw = keywords.strip() or "FinTech"
    encoded_kw = urllib.parse.quote_plus(clean_kw)
    search_url = f"https://www.linkedin.com/search/results/content/?keywords={encoded_kw}&sortBy=%22date_posted%22"
    today_search_url = f"https://www.linkedin.com/search/results/content/?keywords={encoded_kw}&datePosted=%22past-24h%22&sortBy=%22date_posted%22"

    res = {
        "search_url": search_url,
        "today_search_url": today_search_url,
        "keyword": clean_kw,
    }

    if title:
        clean_t = clean_news_title(title)
        words = clean_t.split()[:6]
        if words:
            encoded_title = urllib.parse.quote_plus(" ".join(words))
            res["headline_search_url"] = f"https://www.linkedin.com/search/results/content/?keywords={encoded_title}&sortBy=%22date_posted%22"

    if source_url and source_url.startswith("http"):
        encoded_url = urllib.parse.quote_plus(source_url)
        res["url_search_url"] = f"https://www.linkedin.com/search/results/content/?keywords={encoded_url}&sortBy=%22date_posted%22"

    return res


DISALLOWED_TOPIC_TERMS = {
    "flight", "divert", "cockpit", "crash", "airline", "airport", "plane", "pilot",
    "hijack", "passengers", "kohli", "cricket", "football", "fifa", "sports",
    "murder", "police", "accident", "killed", "casualty", "clash", "bomb", "army",
    "houthi", "war", "missile", "drone", "military", "strike", "attack", "israel",
    "gaza", "yemen", "weapons", "terror", "hostage", "shooting", "smuggling", "drugs"
}

CORE_SECTOR_KEYWORDS = {
    "fintech", "proptech", "open banking", "sama", "central bank", "payment", "payments",
    "escrow", "deed", "title deed", "roshn", "real estate", "property tech", "prop tech",
    "ai", "artificial intelligence", "agentic", "llm", "startup", "startups", "funding",
    "seed round", "series a", "series b", "venture capital", "vc", "tokeniz", "tokenis",
    "digital bank", "digital banking", "credit scoring", "avm", "sarie", "mada", "tamara",
    "tabby", "lean tech", "geidea", "stc pay", "urpay", "d360", "digital transformation",
    "cloud infrastructure", "saudi payments", "bank", "banking", "fintech saudi"
}


def classify_topic_sector(title: str, summary: str = "") -> Dict[str, str]:
    """Classifies a news topic into one of the 4 defined strategic sectors."""
    text = f"{title} {summary}".lower()
    if any(k in text for k in ["sama", "central bank", "البنك المركزي", "sandbox", "open banking", "sarie", "تنظيمات"]):
        return {"code": "sama", "name": "تشريعات SAMA والبنك المركزي", "badge": "🏛️ SAMA & Regulations"}
    elif any(k in text for k in ["proptech", "real estate", "عقار", "roshn", "روشن", "rega", "الهيئة العامة للعقار", "deed", "escrow", "wafi"]):
        return {"code": "proptech", "name": "التقنية العقارية PropTech", "badge": "🏢 PropTech"}
    elif any(k in text for k in ["ai", "artificial intelligence", "ذكاء اصطناعي", "llm", "agentic", "neural", "gpu", "cloud", "infra"]):
        return {"code": "ai", "name": "الذكاء الاصطناعي والبنية التحتية", "badge": "🤖 AI & Tech"}
    elif any(k in text for k in ["fintech", "payment", "مدفوعات", "bank", "banking", "بنك", "mada", "tamara", "tabby", "wallet", "stc pay", "urpay", "lean"]):
        return {"code": "fintech", "name": "التقنية المالية FinTech", "badge": "💳 FinTech"}
    return {"code": "fintech", "name": "التقنية والابتكار", "badge": "⚡ Tech & Growth"}


def is_valid_trending_topic(title: str, summary: str) -> bool:
    """Strictly checks if article belongs to the core technology/financial/real estate domains."""
    combined = f"{title} {summary}".lower()
    if any(bad in combined for bad in DISALLOWED_TOPIC_TERMS):
        return False
    return any(term in combined for term in CORE_SECTOR_KEYWORDS)


def get_today_trending_topics(limit: int = 12, sector_filter: Optional[str] = None) -> List[Dict[str, any]]:
    """
    Fetches the top unread/fresh articles from regional Saudi & GCC FinTech & PropTech feeds (today),
    extracts smart LinkedIn search URLs, and returns structured topic items for the dashboard.
    Strictly filters out non-industry or geopolitical/military news.
    Supports filtering by sector_filter ('fintech', 'proptech', 'ai', 'sama').
    """
    articles = fetch_unread_articles(feeds=SAUDI_GCC_TODAY_FEEDS)
    if not articles:
        articles = fetch_unread_articles()

    topics = []
    seen_titles = set()
    seen_keywords = set()

    for art in articles:
        if not is_valid_trending_topic(art.title, art.summary or ""):
            continue

        clean_title = clean_news_title(art.title)
        if clean_title.lower() in seen_titles:
            continue
        seen_titles.add(clean_title.lower())

        summary = (art.summary or art.title).replace("\n", " ").strip()
        if len(summary) > 280:
            summary = summary[:277] + "..."

        classification = classify_topic_sector(art.title, summary)
        if sector_filter and sector_filter.lower() != "all" and classification["code"] != sector_filter.lower():
            continue

        smart_kw = extract_smart_linkedin_keywords(art.title, summary)
        kw_key = smart_kw.lower()
        if kw_key in seen_keywords and len(topics) < limit:
            continue
        seen_keywords.add(kw_key)

        urls = build_linkedin_search_urls(smart_kw, title=art.title, source_url=art.link)

        topics.append({
            "title": art.title,
            "clean_title": clean_title,
            "source": art.source or "Saudi & GCC Tech",
            "source_url": art.link,
            "published_at": getattr(art, "published_at", None),
            "search_keyword": smart_kw,
            "linkedin_search_url": urls["search_url"],
            "linkedin_search_today_url": urls["today_search_url"],
            "summary": summary,
            "sector": classification["name"],
            "sector_code": classification["code"],
            "sector_badge": classification["badge"],
            "post_text": f"{art.title}\n\n{summary}",
            "is_feed_article": True,
            "is_linkedin_post": False,
        })
        if len(topics) >= limit:
            break

    # If we need more topics to fill the limit, do a second pass allowing same keyword
    if len(topics) < limit:
        for art in articles:
            if not is_valid_trending_topic(art.title, art.summary or ""):
                continue
            clean_title = clean_news_title(art.title)
            if clean_title.lower() in seen_titles:
                continue
            seen_titles.add(clean_title.lower())
            summary = (art.summary or art.title).replace("\n", " ").strip()
            classification = classify_topic_sector(art.title, summary)
            if sector_filter and sector_filter.lower() != "all" and classification["code"] != sector_filter.lower():
                continue

            smart_kw = extract_smart_linkedin_keywords(art.title, summary)
            urls = build_linkedin_search_urls(smart_kw, title=art.title, source_url=art.link)
            topics.append({
                "title": art.title,
                "clean_title": clean_title,
                "source": art.source or "Saudi & GCC Tech",
                "source_url": art.link,
                "published_at": getattr(art, "published_at", None),
                "search_keyword": smart_kw,
                "linkedin_search_url": urls["search_url"],
                "linkedin_search_today_url": urls["today_search_url"],
                "summary": summary,
                "sector": classification["name"],
                "sector_code": classification["code"],
                "sector_badge": classification["badge"],
                "post_text": f"{art.title}\n\n{summary}",
                "is_feed_article": True,
                "is_linkedin_post": False,
            })
            if len(topics) >= limit:
                break

    return topics


def discover_trending_sector_post() -> Dict[str, any]:
    """
    Finds a trending, highly relevant FinTech or PropTech post or news item published TODAY (past 24h)
    in Saudi Arabia or the GCC.
    Returns metadata including title, source link, direct LinkedIn search links, and content snippet.
    """
    topics = get_today_trending_topics(limit=1)
    if topics:
        return topics[0]

    # Curated regional breaking discussion for today as rich fallback
    default_title = "Saudi FinTech & PropTech: SAMA Open Banking & Instant Real Estate Settlement"
    smart_kw = "Saudi Fintech Proptech"
    urls = build_linkedin_search_urls(smart_kw)
    return {
        "title": default_title,
        "clean_title": "SAMA Open Banking & Instant Real Estate Settlement Expansion",
        "source": "Fintech Saudi & PropTech Pulse",
        "source_url": "https://fintechsaudi.com",
        "search_keyword": smart_kw,
        "linkedin_search_url": urls["search_url"],
        "linkedin_search_today_url": urls["today_search_url"],
        "summary": "Recent developments across Saudi Arabia's Open Banking frameworks and automated real estate platforms enabling instant escrow settlement and verified deed integration.",
        "sector": "FinTech & PropTech Saudi Arabia (Today)",
        "post_text": "The Saudi Central Bank (SAMA) and real estate tech platforms accelerate API integration for automated escrow settlement and verified digital title deed transactions across the Kingdom.",
        "is_feed_article": False,
    }


def draft_comment_for_target(
    target_url_or_urn: str = "",
    target_text: str = "",
    target_title: str = "",
    search_keyword: str = "",
    linkedin_search_url: str = "",
    linkedin_search_today_url: str = "",
) -> Dict[str, any]:
    """
    High-level orchestrator that:
    1. Resolves target post:
       - If user entered a real LinkedIn post URL -> extracts URN, points directly to that post.
       - If selected a today topic card -> uses exact title, text, keyword, and LinkedIn search link.
       - If user entered raw post text -> drafts directly on the user's text and builds targeted search links.
    2. Drafts an encouraging, business-first executive comment from Mohamed Elbaloty (CTO @ Sahalat).
    3. Normalizes target URN for LinkedIn API publishing.
    """
    from linkedin_api import get_recent_published_linkedin_posts

    resolved_url = target_url_or_urn.strip()
    resolved_text = target_text.strip()
    resolved_title = target_title.strip()
    source_name = ""
    source_url = None
    linkedin_url = ""
    is_linkedin_post = False
    target_urn = ""

    # Check if the provided URL is a real LinkedIn URL or URN
    is_explicit_linkedin = (
        "linkedin.com" in resolved_url
        or resolved_url.startswith("urn:li:")
        or (resolved_url.isdigit() and len(resolved_url) >= 15)
    )
    is_http_url = resolved_url.startswith("http://") or resolved_url.startswith("https://")

    # If user passed text into the URL field (not a URL)
    if resolved_url and not is_explicit_linkedin and not is_http_url:
        if not resolved_title:
            resolved_title = resolved_url
        if not resolved_text:
            resolved_text = resolved_url
        resolved_url = ""

    if is_explicit_linkedin:
        is_linkedin_post = True
        target_urn = extract_urn_from_linkedin_url(resolved_url)
        linkedin_url = resolved_url if resolved_url.startswith("http") else (
            f"https://www.linkedin.com/feed/update/{target_urn}" if target_urn else "https://www.linkedin.com/feed/"
        )
        if not resolved_text:
            slug_match = re.search(r"linkedin\.com/posts/([^/?]+)", resolved_url)
            if slug_match:
                slug = slug_match.group(1).replace("-", " ")
                resolved_title = f"منشور تقني: {slug[:60]}"
                resolved_text = f"نقاش قطاعي حول: {slug}"
            else:
                resolved_title = f"منشور على LinkedIn ({target_urn or 'تفاعل مجتمعي'})"
                resolved_text = "نقاش تنفيذي متخصص في قطاع التقنية المالية والتحول الرقمي والبنية التحتية السحابية."
        source_name = "LinkedIn Post"
        if not search_keyword or search_keyword in ["FinTech Saudi", "Saudi Fintech", "Saudi Fintech Proptech"]:
            search_keyword = extract_smart_linkedin_keywords(resolved_title, resolved_text)
        urls = build_linkedin_search_urls(search_keyword, title=resolved_title, source_url=resolved_url)
        linkedin_search_url = urls["search_url"]
        linkedin_search_today_url = urls["today_search_url"]
    elif resolved_title or (resolved_url and is_http_url) or resolved_text:
        is_linkedin_post = False
        source_url = resolved_url if is_http_url else None
        if not resolved_title:
            resolved_title = resolved_text.split("\n")[0][:70] + ("..." if len(resolved_text) > 70 else "") if resolved_text else "Saudi FinTech & PropTech Topic"
        if not search_keyword or search_keyword in ["FinTech Saudi", "Saudi Fintech", "Saudi Fintech Proptech"]:
            search_keyword = extract_smart_linkedin_keywords(resolved_title, resolved_text)
        urls = build_linkedin_search_urls(search_keyword, title=resolved_title, source_url=source_url or "")
        if not linkedin_search_url or "keywords=FinTech+Saudi" in linkedin_search_url or "keywords=Saudi+Fintech" in linkedin_search_url:
            linkedin_search_url = urls["search_url"]
        if not linkedin_search_today_url or "keywords=FinTech+Saudi" in linkedin_search_today_url:
            linkedin_search_today_url = urls["today_search_url"]
        linkedin_url = linkedin_search_url
        source_name = "Tech News & Industry"
    else:
        # No URL, title, or text provided: discover trending sector topic for today
        trending = discover_trending_sector_post()
        resolved_title = trending["title"]
        resolved_text = trending["post_text"]
        source_name = trending["source"]
        source_url = trending.get("source_url")
        search_keyword = trending.get("search_keyword", "FinTech")
        urls = build_linkedin_search_urls(search_keyword, title=resolved_title, source_url=source_url or "")
        linkedin_url = urls["search_url"]
        linkedin_search_url = urls["search_url"]
        linkedin_search_today_url = urls["today_search_url"]
        is_linkedin_post = False

    generator = CommentGenerator()
    comment = generator.generate_comment(
        post_content=resolved_text or resolved_title,
        post_title=resolved_title,
        post_author=source_name,
    )

    recent_user_posts = get_recent_published_linkedin_posts(limit=3)

    return {
        "success": True,
        "is_linkedin_post": is_linkedin_post,
        "can_publish": True,
        "post_title": resolved_title,
        "post_urn": target_urn if is_linkedin_post else None,
        "post_url": linkedin_url,
        "linkedin_url": linkedin_url,
        "linkedin_search_url": linkedin_search_url,
        "linkedin_search_today_url": linkedin_search_today_url,
        "search_keyword": search_keyword,
        "source_url": source_url,
        "target_url": source_url or "",
        "post_content_snippet": resolved_text[:240] + ("..." if len(resolved_text) > 240 else ""),
        "comment_text": comment,
        "author_persona": "Mohamed Elbaloty, CTO @ Sahalat",
        "recent_user_posts": recent_user_posts,
    }


def reply_to_unanswered_comments(max_replies: int = 4) -> Dict[str, any]:
    """
    Replies once to new comments on our recent posts.
    Stops at four replies a day. Skips our own comments and comments already answered.
    """
    from linkedin_api import LinkedInAPIClient, get_recent_published_linkedin_posts, linkedin_token_problem

    if linkedin_token_problem():
        return {"success": False, "replied": 0, "reason": "LinkedIn token expired"}

    settings = load_comment_settings()
    today_str = datetime.now().strftime("%Y-%m-%d")
    if settings.get("replies_date") != today_str:
        settings["replies_today"] = 0
        settings["replies_date"] = today_str
    if settings.get("replies_today", 0) >= max_replies:
        save_comment_settings(settings)
        return {"success": True, "replied": 0, "reason": "daily reply limit"}

    answered = set(settings.get("replied_comment_urns") or [])
    posts = [p for p in get_recent_published_linkedin_posts(limit=5) if str(p.get("urn", "")).startswith("urn:li:")]
    if not posts:
        save_comment_settings(settings)
        return {"success": True, "replied": 0, "reason": "no published posts yet"}

    client = LinkedInAPIClient()
    generator = CommentGenerator()
    sent = 0
    for post in posts:
        if settings.get("replies_today", 0) >= max_replies:
            break
        listed = client.list_post_comments(post["urn"])
        if listed.get("permission_denied"):
            save_comment_settings(settings)
            logger.warning(
                "LinkedIn token cannot read comments yet. Replies stay off until the app can read social actions."
            )
            return {
                "success": False,
                "replied": sent,
                "permission_denied": True,
                "reason": listed.get("error"),
            }
        if not listed.get("success"):
            logger.info("Could not list comments on %s: %s", post.get("urn"), listed.get("error"))
            continue
        for comment in listed.get("comments") or []:
            if settings.get("replies_today", 0) >= max_replies:
                break
            if comment["urn"] in answered:
                continue
            reply = generator.generate_reply(comment["text"], post.get("title") or "")
            result = client.reply_to_comment(post["urn"], comment["urn"], reply)
            if not result.get("success"):
                logger.info("Reply was not published on %s: %s", comment["urn"], result.get("error"))
                continue
            answered.add(comment["urn"])
            settings["replies_today"] = settings.get("replies_today", 0) + 1
            sent += 1
            logger.info("Replied to comment on %s", post.get("title") or post["urn"])

    settings["replied_comment_urns"] = list(answered)[-200:]
    save_comment_settings(settings)
    return {"success": True, "replied": sent}


def execute_linkedin_comment(
    target_urn_or_url: str,
    comment_text: str,
    post_title: str = "",
) -> Dict[str, any]:
    """
    Executes a live comment or executive discussion post on LinkedIn and records the action in history.
    1. If target_urn_or_url is a real LinkedIn post (starts with urn:li: or is a linkedin.com post URL):
       Posts a direct comment under that LinkedIn post via REST API.
    2. If target_urn_or_url is an external news topic or article without a LinkedIn post URN:
       Publishes an executive perspective post / quote share on Mohamed Elbaloty's LinkedIn profile
       referencing the topic/article, ensuring immediate live publication without blocking!
    """
    from linkedin_api import LinkedInAPIClient

    target = (target_urn_or_url or "").strip()
    target_urn = extract_urn_from_linkedin_url(target)

    if target_urn and target_urn.startswith("urn:li:"):
        res = publish_comment_to_linkedin(target_urn_or_url=target_urn, comment_text=comment_text)
        action_type = "comment"
        public_url = res.get("public_url", f"https://www.linkedin.com/feed/update/{target_urn}")
    else:
        return {
            "success": False,
            "error": "لم يتم العثور على رابط منشور صالح في LinkedIn (URN). للتعليق المباشر، يُرجى إدخال رابط منشور حقيقي على LinkedIn (مثل: https://www.linkedin.com/posts/... أو /feed/update/...) أو اختيار أحد منشورات حسابك المنشورة.",
            "action_type": "invalid_target",
        }

    # Record in history
    settings = load_comment_settings()
    today_str = datetime.now().strftime("%Y-%m-%d")
    if settings.get("last_comment_date") != today_str:
        settings["comments_today"] = 0
        settings["last_comment_date"] = today_str

    if res.get("success"):
        settings["comments_today"] = settings.get("comments_today", 0) + 1
        settings["last_comment_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    history_item = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "target_urn": target_urn or target,
        "post_title": post_title or target_urn or "Saudi FinTech / PropTech Discussion",
        "comment_text": comment_text,
        "action_type": action_type,
        "success": res.get("success", False),
        "public_url": public_url,
        "error": res.get("error"),
    }
    history = settings.get("history", [])
    history.insert(0, history_item)
    settings["history"] = history[:30]  # Keep last 30 comments
    save_comment_settings(settings)

    return {
        "success": res.get("success", False),
        "public_url": public_url,
        "post_urn": res.get("post_urn") or target_urn,
        "action_type": action_type,
        "error": res.get("error"),
    }


def draft_reshare_for_target(
    target_url_or_urn: str = "",
    target_text: str = "",
    target_title: str = "",
    search_keyword: str = "",
    linkedin_search_url: str = "",
    linkedin_search_today_url: str = "",
) -> Dict[str, any]:
    """
    Orchestrates drafting a Quote Repost / Reshare with executive commentary:
    1. Resolves target post / topic (or discovers today's top trending FinTech/PropTech topic).
    2. Drafts high-reach executive reshare commentary from Mohamed Elbaloty (CTO @ Sahalat).
    3. Prepares URN and article links for live LinkedIn publishing.
    """
    resolved_url = target_url_or_urn.strip()
    resolved_text = target_text.strip()
    resolved_title = target_title.strip()
    source_name = ""
    source_url = None
    target_urn = ""
    is_linkedin_post = False

    is_explicit_linkedin = (
        "linkedin.com" in resolved_url
        or resolved_url.startswith("urn:li:")
        or (resolved_url.isdigit() and len(resolved_url) >= 15)
    )
    is_http_url = resolved_url.startswith("http://") or resolved_url.startswith("https://")

    if resolved_url and not is_explicit_linkedin and not is_http_url:
        if not resolved_title:
            resolved_title = resolved_url
        if not resolved_text:
            resolved_text = resolved_url
        resolved_url = ""

    if is_explicit_linkedin:
        is_linkedin_post = True
        target_urn = extract_urn_from_linkedin_url(resolved_url)
        source_url = resolved_url
        if not resolved_text:
            slug_match = re.search(r"linkedin\.com/posts/([^/?]+)", resolved_url)
            if slug_match:
                slug = slug_match.group(1).replace("-", " ")
                resolved_title = f"منشور تقني: {slug[:60]}"
                resolved_text = f"نقاش قطاعي حول: {slug}"
            else:
                resolved_title = f"منشور على LinkedIn ({target_urn or 'تفاعل مجتمعي'})"
                resolved_text = "نقاش تنفيذي متخصص في قطاع التقنية المالية والتحول الرقمي والبنية التحتية السحابية."
        source_name = "LinkedIn Post"
        if not search_keyword or search_keyword in ["FinTech Saudi", "Saudi Fintech", "Saudi Fintech Proptech"]:
            search_keyword = extract_smart_linkedin_keywords(resolved_title, resolved_text)
        urls = build_linkedin_search_urls(search_keyword, title=resolved_title, source_url=resolved_url)
        linkedin_search_url = urls["search_url"]
    elif resolved_title or (resolved_url and is_http_url) or resolved_text:
        is_linkedin_post = False
        source_url = resolved_url if is_http_url else None
        if not resolved_title:
            resolved_title = resolved_text.split("\n")[0][:70] + ("..." if len(resolved_text) > 70 else "") if resolved_text else "Saudi FinTech & PropTech Topic"
        if not search_keyword or search_keyword in ["FinTech Saudi", "Saudi Fintech", "Saudi Fintech Proptech"]:
            search_keyword = extract_smart_linkedin_keywords(resolved_title, resolved_text)
        urls = build_linkedin_search_urls(search_keyword, title=resolved_title, source_url=source_url or "")
        if not linkedin_search_url or "keywords=FinTech+Saudi" in linkedin_search_url or "keywords=Saudi+Fintech" in linkedin_search_url:
            linkedin_search_url = urls["search_url"]
        source_name = "Industry Source"
    else:
        # Discover today's top trending topic
        trending = discover_trending_sector_post()
        resolved_title = trending["title"]
        resolved_text = trending["post_text"]
        source_name = trending["source"]
        source_url = trending.get("source_url")
        search_keyword = trending.get("search_keyword", "FinTech")
        urls = build_linkedin_search_urls(search_keyword, title=resolved_title, source_url=source_url or "")
        linkedin_search_url = urls["search_url"]
        is_linkedin_post = False

    generator = CommentGenerator()
    commentary = generator.generate_reshare_commentary(
        post_content=resolved_text or resolved_title,
        post_title=resolved_title,
        post_author=source_name,
    )

    return {
        "success": True,
        "mode": "reshare",
        "post_title": resolved_title,
        "post_urn": target_urn if is_linkedin_post else None,
        "target_url": source_url or "",
        "source_url": source_url,
        "source_name": source_name,
        "search_keyword": search_keyword,
        "linkedin_search_url": linkedin_search_url,
        "post_content_snippet": resolved_text[:280] + ("..." if len(resolved_text) > 280 else ""),
        "commentary": commentary,
        "author_persona": "Mohamed Elbaloty, CTO @ Sahalat",
    }


def execute_linkedin_reshare(
    commentary: str,
    target_urn_or_url: str = "",
    post_title: str = "",
) -> Dict[str, any]:
    """
    Executes a live reshare / quote repost on LinkedIn via official REST API.
    Updates daily reshares count and records audit history in comment_settings.json.
    """
    from linkedin_api import LinkedInAPIClient

    client = LinkedInAPIClient()
    target = target_urn_or_url.strip()
    parent_urn = None
    article_url = None

    if target.startswith("urn:li:") or ("linkedin.com" in target and ("/posts/" in target or "/update/" in target or "/feed/" in target)):
        parent_urn = extract_urn_from_linkedin_url(target) if "linkedin.com" in target else target
    elif target.startswith("http://") or target.startswith("https://"):
        article_url = target

    res = client.reshare_post(
        commentary=commentary,
        parent_urn=parent_urn,
        article_url=article_url or target,
        article_title=post_title or "FinTech & PropTech Regional Executive Insights",
    )

    if res.get("success"):
        settings = load_comment_settings()
        today_str = datetime.now().strftime("%Y-%m-%d")
        if settings.get("last_comment_date") != today_str:
            settings["comments_today"] = 0
            settings["reshares_today"] = 0
            settings["last_comment_date"] = today_str

        settings["reshares_today"] = settings.get("reshares_today", 0) + 1
        settings["last_reshare_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        history_item = {
            "type": "reshare",
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "target_urn": parent_urn,
            "target_url": target,
            "post_title": post_title,
            "commentary_snippet": commentary[:120] + "...",
            "published_urn": res.get("post_urn"),
            "public_url": res.get("public_url"),
            "method": res.get("method"),
            "success": True,
        }
        history = settings.get("history", [])
        history.insert(0, history_item)
        settings["history"] = history[:50]
        save_comment_settings(settings)

    return res
