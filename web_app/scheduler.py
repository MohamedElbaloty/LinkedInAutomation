"""
Persistent Background Scheduler Service for Cloud and Local Automation.
Manages one daily operator post (13:15) plus replies to comments on that post.
"""

import asyncio
import html
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from config import BASE_DIR, DEFAULT_SCHEDULE_TIMES, SCHEDULE_TIMES, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from fetcher import get_latest_unread_article, mark_as_posted
from ai_generator import create_ai_bundle
from linkedin_api import publish_article_to_linkedin_safe
from video_extractor import extract_and_download_video

logger = logging.getLogger(__name__)

SCHEDULE_CONFIG_FILE = BASE_DIR / "schedule_config.json"
TIMEZONE_STR = os.getenv("TIMEZONE", "Africa/Cairo").strip() or "Africa/Cairo"


def load_schedule_settings() -> Dict[str, any]:
    """Loads scheduler settings from disk or defaults."""
    if SCHEDULE_CONFIG_FILE.exists():
        try:
            with open(SCHEDULE_CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            logger.warning("Error reading %s: %s", SCHEDULE_CONFIG_FILE, e)
            return _default_schedule_settings()
        if (
            data.get("strategy") == "Tech Organic Growth (3 Daily Windows)"
            and data.get("times") == ["08:45", "13:15", "18:45"]
        ):
            data["times"] = list(DEFAULT_SCHEDULE_TIMES)
            data["strategy"] = "Inbound Connect (1 daily operator post)"
            save_schedule_settings(data)
        return data

    return _default_schedule_settings()


def _default_schedule_settings() -> Dict[str, any]:
    """Builds and persists the single daily inbound-connect posting window."""
    default_settings = {
        "enabled": True,
        "times": SCHEDULE_TIMES or DEFAULT_SCHEDULE_TIMES,
        "strategy": "Inbound Connect (1 daily operator post)",
        "last_run": None,
        "next_run": None,
    }
    save_schedule_settings(default_settings)
    return default_settings


def save_schedule_settings(settings: Dict[str, any]) -> None:
    """Persists scheduler settings to disk."""
    try:
        with open(SCHEDULE_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.error("Failed to save schedule settings: %s", e)


_TG_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_TG_MEDIA_TIMEOUTS = {
    "connect_timeout": 20,
    "read_timeout": 40,
    "write_timeout": 90,
    "pool_timeout": 20,
}


def _render_telegram_html(raw: str) -> str:
    """Turns balanced **bold** markers into HTML and escapes everything else."""
    pieces: List[str] = []
    pos = 0
    for match in _TG_BOLD_RE.finditer(raw):
        pieces.append(html.escape(raw[pos:match.start()]))
        pieces.append("<b>" + html.escape(match.group(1)) + "</b>")
        pos = match.end()
    pieces.append(html.escape(raw[pos:]))
    return "".join(pieces)


def _to_telegram_html(text: str, limit: int) -> str:
    """
    Builds a Telegram HTML string that fits `limit` characters.
    Dynamic captions often contain `_`, `*`, or `[` and used to be truncated
    through an open Markdown entity, which Telegram rejects.
    """
    raw = (text or "").strip()
    if not raw:
        return ""

    def _render_cut(source: str) -> str:
        piece = source.rstrip()
        if piece.count("**") % 2 == 1:
            cut = piece.rfind("**")
            piece = piece[:cut].rstrip() if cut >= 0 else piece
        if piece != raw:
            piece = piece + "…"
        return _render_telegram_html(piece)

    rendered = _render_telegram_html(raw)
    if len(rendered) <= limit:
        return rendered

    lo, hi = 0, len(raw)
    best = ""
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = _render_cut(raw[:mid])
        if candidate and len(candidate) <= limit:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return best or "…"


def _plain_telegram_text(text: str, limit: int) -> str:
    """Plain-text fallback with Markdown markers removed so the retry stays readable."""
    raw = re.sub(r"\*\*(.+?)\*\*", r"\1", (text or "").strip(), flags=re.DOTALL)
    if len(raw) <= limit:
        return raw
    return raw[: max(0, limit - 1)].rstrip() + "…"


async def send_telegram_broadcast(
    bot,
    chat_id: str,
    text: str,
    caption: str,
    media_path: Optional[Path] = None,
) -> bool:
    """
    Resilient Telegram publisher supporting native Video, Photo, or Text.
    Captions are sent as HTML so unescaped `_`, `*`, and `[` in AI copy
    cannot open a Markdown entity. Length is measured on the escaped string
    so a cut never lands inside a tag. If Telegram still rejects the caption,
    the same upload is retried once as plain text.
    """
    from telegram.constants import ParseMode

    plain_caption = _plain_telegram_text(caption, 1024)
    html_caption = _to_telegram_html(caption, 1024)
    plain_text = _plain_telegram_text(text or caption, 4096)
    html_text = _to_telegram_html(text or caption, 4096)

    # Determine media type if file exists
    is_video = False
    is_image = False
    resolved_path: Optional[Path] = None

    if media_path:
        p = Path(media_path)
        if p.exists() and p.stat().st_size > 0:
            resolved_path = p
            ext = p.suffix.lower()
            if ext in [".mp4", ".mov", ".mkv", ".webm", ".m4v"]:
                is_video = True
            elif ext in [".jpg", ".jpeg", ".png", ".webp"]:
                is_image = True

    def _is_entity_error(exc: Exception) -> bool:
        err_str = str(exc).lower()
        return "can't parse entities" in err_str or "can't find end of the entity" in err_str

    # 1. Try sending Native Video
    if is_video and resolved_path:
        logger.info("Delivering native video to Telegram: %s", resolved_path.name)
        try:
            with open(resolved_path, "rb") as vf:
                await bot.send_video(
                    chat_id=chat_id,
                    video=vf,
                    caption=html_caption,
                    parse_mode=ParseMode.HTML,
                    supports_streaming=True,
                    **_TG_MEDIA_TIMEOUTS,
                )
            return True
        except Exception as e:
            if _is_entity_error(e):
                logger.warning("Telegram video caption rejected (%s). Retrying as plain text...", e)
                with open(resolved_path, "rb") as vf:
                    await bot.send_video(
                        chat_id=chat_id,
                        video=vf,
                        caption=plain_caption,
                        parse_mode=None,
                        supports_streaming=True,
                        **_TG_MEDIA_TIMEOUTS,
                    )
                return True
            logger.warning("Failed sending video to Telegram (%s). Falling back to text/image.", e)

    # 2. Try sending Studio Infographic Photo
    if is_image and resolved_path:
        logger.info("Delivering studio infographic to Telegram: %s", resolved_path.name)
        try:
            with open(resolved_path, "rb") as pf:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=pf,
                    caption=html_caption,
                    parse_mode=ParseMode.HTML,
                    **_TG_MEDIA_TIMEOUTS,
                )
            return True
        except Exception as e:
            if _is_entity_error(e):
                logger.warning("Telegram photo caption rejected (%s). Retrying as plain text...", e)
                with open(resolved_path, "rb") as pf:
                    await bot.send_photo(
                        chat_id=chat_id,
                        photo=pf,
                        caption=plain_caption,
                        parse_mode=None,
                        **_TG_MEDIA_TIMEOUTS,
                    )
                return True
            logger.warning("Failed sending photo to Telegram (%s). Falling back to text message.", e)

    # 3. Text Message Fallback
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=html_text,
            parse_mode=ParseMode.HTML,
        )
        return True
    except Exception as e:
        if _is_entity_error(e):
            logger.warning("Telegram text caption rejected (%s). Retrying as plain text...", e)
            await bot.send_message(
                chat_id=chat_id,
                text=plain_text,
                parse_mode=None,
            )
            return True
        raise e


class GrowthSchedulerService:
    """Orchestrates scheduled background publishing jobs."""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.current_settings = load_schedule_settings()
        self.is_running_job = False

    def start(self) -> None:
        """Starts the scheduler with active jobs."""
        if not self.scheduler.running:
            self.rebuild_jobs()
            self.scheduler.start()
            logger.info("Autonomous LinkedIn Growth Scheduler started!")

    def stop(self) -> None:
        """Stops the scheduler."""
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
            logger.info("Scheduler stopped.")

    def rebuild_jobs(self) -> None:
        """Clears existing jobs and registers new ones based on current settings."""
        self.scheduler.remove_all_jobs()
        self.current_settings = load_schedule_settings()

        if not self.current_settings.get("enabled", True):
            logger.info("Scheduler is disabled in settings. No active cron jobs.")
            return

        times = self.current_settings.get("times", DEFAULT_SCHEDULE_TIMES)
        for t in times:
            try:
                parts = t.strip().split(":")
                hour = int(parts[0])
                minute = int(parts[1]) if len(parts) > 1 else 0

                job_id = f"linkedin_post_{hour:02d}_{minute:02d}"
                self.scheduler.add_job(
                    self.execute_pipeline_job,
                    trigger=CronTrigger(hour=hour, minute=minute, timezone=TIMEZONE_STR),
                    id=job_id,
                    replace_existing=True,
                    name=f"LinkedIn Organic Post at {t} ({TIMEZONE_STR})",
                )
                logger.info("Registered scheduled job: %s at %02d:%02d (%s timezone)", job_id, hour, minute, TIMEZONE_STR)
            except Exception as e:
                logger.error("Failed to register job for time '%s': %s", t, e)

        # Check and register autonomous commenting schedule
        try:
            from comment_engine import load_comment_settings
            c_settings = load_comment_settings()
            if c_settings.get("auto_comment_enabled", False):
                self.scheduler.add_job(
                    self.execute_comment_job,
                    trigger=CronTrigger(hour="9,12,15,19", minute=30, timezone=TIMEZONE_STR),
                    id="auto_comment_job",
                    replace_existing=True,
                    name=f"LinkedIn Organic Commenting ({TIMEZONE_STR})",
                )
                logger.info("Registered autonomous commenting job at 09:30, 12:30, 15:30, 19:30 (%s)", TIMEZONE_STR)
            else:
                if self.scheduler.get_job("auto_comment_job"):
                    self.scheduler.remove_job("auto_comment_job")
        except Exception as c_err:
            logger.debug("Comment job registration skipped: %s", c_err)

        self.scheduler.add_job(
            self.execute_reply_job,
            trigger=CronTrigger(hour="10,16,21", minute=15, timezone=TIMEZONE_STR),
            id="inbound_reply_job",
            replace_existing=True,
            name=f"Reply to comments on own LinkedIn posts ({TIMEZONE_STR})",
        )
        logger.info("Registered inbound reply job at 10:15, 16:15, 21:15 (%s)", TIMEZONE_STR)

    def update_times(self, new_times: List[str], enabled: bool = True) -> Dict[str, any]:
        """Updates schedule times and rebuilds cron jobs."""
        cleaned_times = []
        for t in new_times:
            t = t.strip()
            if ":" in t:
                cleaned_times.append(t)

        self.current_settings["times"] = cleaned_times or DEFAULT_SCHEDULE_TIMES
        self.current_settings["enabled"] = enabled
        save_schedule_settings(self.current_settings)
        self.rebuild_jobs()
        return self.current_settings

    async def execute_pipeline_job(self) -> Dict[str, any]:
        """Core publishing routine executed either on schedule or via 'Publish Now' (LinkedIn + Telegram)."""
        if self.is_running_job:
            logger.warning("A publishing job is already in progress. Skipping duplicate run.")
            return {"success": False, "error": "Job already running"}

        self.is_running_job = True
        result = {
            "success": False,
            "timestamp": datetime.now().isoformat(),
            "article_title": "",
            "media_type": "none",
            "linkedin": {},
            "telegram_sent": False,
            "error": None,
        }

        try:
            logger.info("Triggering autonomous news discovery (FinTech / PropTech / AI)...")
            article = get_latest_unread_article()
            if not article:
                logger.info("No unread AI/FinTech/PropTech articles found in configured feeds.")
                result["error"] = "No new unread articles available"
                return result

            result["article_title"] = article.title
            logger.info("Processing article: '%s' from %s", article.title, article.source)

            loop = asyncio.get_running_loop()

            # 1. Scan for native video on article page (e.g. YouTube demo, MP4, ROSHN/NEOM project showcase)
            logger.info("Scanning article page for native video: %s", article.link)
            video_path = await loop.run_in_executor(None, extract_and_download_video, article.link, article.id)

            has_video = video_path is not None and video_path.exists()
            if has_video:
                result["media_type"] = "video"
                logger.info("Native video acquired (%s)! Skipping static image generation to post video directly.", video_path.name)
            else:
                result["media_type"] = "image"
                logger.info("No native video found on page. Falling back to Nano Banana Pro studio infographic.")

            # 2. Generate LinkedIn copy and dynamic modern visual if no video
            bundle = await loop.run_in_executor(None, create_ai_bundle, article, has_video)

            post_text = bundle.get("linkedin_post") or bundle.get("post_text", "")
            telegram_caption = bundle.get("telegram_caption") or bundle.get("short_hook", "")
            visual_archetype = bundle.get("visual_archetype", "editorial_hero")
            result["visual_archetype"] = visual_archetype
            logger.info("Dynamic Art Direction selected visual archetype: '%s'", visual_archetype)
            media_path = video_path if has_video else (Path(bundle["image_path"]) if bundle.get("image_path") else None)

            # 3. Publish to LinkedIn (Safe official REST API or browser fallback)
            logger.info(
                "Publishing in-depth article to LinkedIn (Length: %d chars, media: %s, archetype: %s)...",
                len(post_text),
                result["media_type"],
                visual_archetype,
            )
            try:
                def _publish_lk():
                    return publish_article_to_linkedin_safe(post_text, media_path=media_path)

                linkedin_res = await loop.run_in_executor(None, _publish_lk)
                result["linkedin"] = linkedin_res
                logger.info("LinkedIn publishing result: %s", linkedin_res)
                if linkedin_res.get("success") and linkedin_res.get("post_urn"):
                    from linkedin_api import record_published_linkedin_post
                    record_published_linkedin_post(
                        urn=linkedin_res.get("post_urn", ""),
                        public_url=linkedin_res.get("public_url", ""),
                        title=article.title
                    )
            except Exception as lk_exc:
                logger.error("LinkedIn publish step failed: %s", lk_exc)
                result["linkedin"] = {"success": False, "error": str(lk_exc)}

            # 4. Deliver to Telegram channel / chat as unified post
            if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
                try:
                    from telegram import Bot
                    bot = Bot(token=TELEGRAM_BOT_TOKEN)
                    caption = f"🚀 **[LinkedIn Auto-Publish]**\n{telegram_caption}"

                    sent = await send_telegram_broadcast(
                        bot=bot,
                        chat_id=TELEGRAM_CHAT_ID,
                        text=post_text,
                        caption=caption,
                        media_path=media_path,
                    )
                    result["telegram_sent"] = sent
                    logger.info("Delivered live post to Telegram successfully!")
                except Exception as tg_err:
                    logger.warning("Telegram notification failed: %s", tg_err)

            # 5. Mark article as posted in SQLite database
            mark_as_posted(article.id, article.title, article.published_at)

            # Update settings with last run
            self.current_settings["last_run"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            save_schedule_settings(self.current_settings)

            result["success"] = True
            logger.info("Autonomous execution completed successfully!")

        except Exception as e:
            logger.error("Error executing publishing pipeline: %s", e, exc_info=True)
            result["error"] = str(e)
        finally:
            self.is_running_job = False

        return result

    async def execute_telegram_job(self) -> Dict[str, any]:
        """Publishes directly and EXCLUSIVELY to Telegram (NEVER to LinkedIn)."""
        if self.is_running_job:
            logger.warning("A publishing job is already in progress. Skipping duplicate run.")
            return {"success": False, "error": "Job already running"}

        self.is_running_job = True
        result = {
            "success": False,
            "timestamp": datetime.now().isoformat(),
            "article_title": "",
            "media_type": "none",
            "telegram_sent": False,
            "error": None,
        }

        try:
            logger.info("Triggering Telegram-exclusive news discovery (FinTech / PropTech / AI)...")
            article = get_latest_unread_article()
            if not article:
                logger.info("No unread AI/FinTech/PropTech articles found in configured feeds.")
                result["error"] = "No new unread articles available"
                return result

            result["article_title"] = article.title
            logger.info("Processing article exclusively for Telegram: '%s' from %s", article.title, article.source)

            loop = asyncio.get_running_loop()

            # 1. Scan for native video on article page
            logger.info("Scanning article page for native video: %s", article.link)
            video_path = await loop.run_in_executor(None, extract_and_download_video, article.link, article.id)

            has_video = video_path is not None and video_path.exists()
            if has_video:
                result["media_type"] = "video"
                logger.info("Native video acquired (%s)! Skipping static image generation to post video to Telegram.", video_path.name)
            else:
                result["media_type"] = "image"
                logger.info("No native video found on page. Generating Nano Banana Pro studio infographic for Telegram.")

            # 2. Generate copy and dynamic modern visual if no video
            bundle = await loop.run_in_executor(None, create_ai_bundle, article, has_video)

            post_text = bundle.get("linkedin_post") or bundle.get("post_text", "")
            telegram_caption = bundle.get("telegram_caption") or bundle.get("short_hook", "")
            visual_archetype = bundle.get("visual_archetype", "editorial_hero")
            result["visual_archetype"] = visual_archetype
            logger.info("Telegram Dynamic Art Direction selected visual archetype: '%s'", visual_archetype)
            media_path = video_path if has_video else (Path(bundle["image_path"]) if bundle.get("image_path") else None)

            # 3. Deliver to Telegram channel / chat (EXCLUSIVELY - NEVER TO LINKEDIN)
            if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
                try:
                    from telegram import Bot
                    bot = Bot(token=TELEGRAM_BOT_TOKEN)
                    caption = f"🚀 **[AI & FinTech GCC Intelligence]**\n{telegram_caption}"

                    sent = await send_telegram_broadcast(
                        bot=bot,
                        chat_id=TELEGRAM_CHAT_ID,
                        text=post_text,
                        caption=caption,
                        media_path=media_path,
                    )
                    result["telegram_sent"] = sent
                    result["success"] = True
                    logger.info("Delivered post to Telegram successfully (Telegram exclusive)!")
                except Exception as tg_err:
                    logger.error("Telegram delivery failed: %s", tg_err)
                    result["error"] = f"Telegram error: {str(tg_err)}"
                    return result
            else:
                result["error"] = "Telegram credentials (TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID) are missing."
                return result

            # 4. Mark article as posted in SQLite database
            mark_as_posted(article.id, article.title, article.published_at)

            # Update settings with last run
            self.current_settings["last_run"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            save_schedule_settings(self.current_settings)

            result["success"] = True

        except Exception as e:
            logger.error("Error executing Telegram publishing: %s", e, exc_info=True)
            result["error"] = str(e)
        finally:
            self.is_running_job = False

        return result

    async def execute_comment_job(self) -> Dict[str, any]:
        """Autonomous organic commenting cycle on trending sector discussions."""
        try:
            from comment_engine import load_comment_settings, draft_comment_for_target, execute_linkedin_comment
            c_settings = load_comment_settings()
            if not c_settings.get("auto_comment_enabled", False):
                return {"success": False, "reason": "Auto commenting is disabled"}

            if c_settings.get("comments_today", 0) >= c_settings.get("max_daily_comments", 4):
                logger.info("Daily comment limit reached. Skipping autonomous comment cycle.")
                return {"success": False, "reason": "Daily comment limit reached"}

            loop = asyncio.get_running_loop()
            draft = await loop.run_in_executor(None, draft_comment_for_target)
            target_urn = draft.get("post_urn")

            if not target_urn or not target_urn.startswith("urn:li:"):
                logger.info("Auto-comment target does not have a live LinkedIn URN (%s). Saved for manual test.", draft.get("post_title"))
                return {"success": True, "draft": draft, "published": False}

            def _comment():
                return execute_linkedin_comment(
                    target_urn_or_url=target_urn,
                    comment_text=draft["comment_text"],
                    post_title=draft["post_title"],
                )

            res = await loop.run_in_executor(None, _comment)
            logger.info("Autonomous LinkedIn comment cycle executed: %s", res)
            return res
        except Exception as e:
            logger.error("Error executing autonomous comment cycle: %s", e)
            return {"success": False, "error": str(e)}

    async def execute_reply_job(self) -> Dict[str, any]:
        """Replies once to new comments on our own recent posts."""
        try:
            from comment_engine import reply_to_unanswered_comments
            loop = asyncio.get_running_loop()
            res = await loop.run_in_executor(None, reply_to_unanswered_comments)
            logger.info("Inbound reply cycle: %s", res)
            return res
        except Exception as e:
            logger.error("Error replying to LinkedIn comments: %s", e)
            return {"success": False, "error": str(e)}


# Global scheduler service instance
scheduler_service = GrowthSchedulerService()
