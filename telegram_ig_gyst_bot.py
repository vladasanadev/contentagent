import asyncio
import json
import logging
import os
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import feedparser
import httpx
from dotenv import load_dotenv
from instagrapi import Client
from telegram import Update
from telegram.ext import Application, ApplicationBuilder, CommandHandler, ContextTypes, Defaults

try:
    from openai import OpenAI
except Exception:  # pragma: no cover - optional dependency
    OpenAI = None


BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = Path(os.getenv("BOT_STATE_FILE", str(BASE_DIR / ".bot_state.json")))
DEFAULT_TZ = "Asia/Bangkok"
DEFAULT_DAILY_TIME = "09:00"
DEFAULT_WEEKLY_DAY = "mon"
DEFAULT_WEEKLY_TIME = "09:00"
DEFAULT_MAX_MEDIA = 12
DEFAULT_HEADLINE_LIMIT = 12

NEWS_FEEDS = [
    "https://news.ycombinator.com/rss",
    "https://techcrunch.com/feed/",
    "https://www.theverge.com/rss/index.xml",
    "https://feeds.arstechnica.com/arstechnica/index",
]

RESEARCH_FEEDS = [
    "https://openai.com/news/rss.xml",
    "https://www.anthropic.com/news/rss.xml",
]

ARXIV_SEARCH_URLS = [
    "https://export.arxiv.org/api/query?search_query=cat:cs.AI&sortBy=submittedDate&sortOrder=descending&start=0&max_results=5",
    "https://export.arxiv.org/api/query?search_query=cat:cs.LG&sortBy=submittedDate&sortOrder=descending&start=0&max_results=5",
    "https://export.arxiv.org/api/query?search_query=cat:cs.CL&sortBy=submittedDate&sortOrder=descending&start=0&max_results=5",
]


@dataclass
class Creator:
    username: str
    label: str
    weekly: bool = False


@dataclass
class Settings:
    telegram_bot_token: str
    instagram_username: str = ""
    instagram_password: str = ""
    instagram_sessionid: str = ""
    timezone: str = DEFAULT_TZ
    daily_time: str = DEFAULT_DAILY_TIME
    weekly_day: str = DEFAULT_WEEKLY_DAY
    weekly_time: str = DEFAULT_WEEKLY_TIME
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    disable_openai: bool = False
    max_media: int = DEFAULT_MAX_MEDIA
    headline_limit: int = DEFAULT_HEADLINE_LIMIT
    creators: List[Creator] = field(default_factory=list)

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load_settings() -> Settings:
    load_dotenv()

    creators = [
        Creator(username="galinie_codes", label="galinie_codes"),
        Creator(username="mikheleva", label="mikheleva"),
        Creator(username="nastyabeggin", label="nastyabeggin"),
        Creator(username="nataindata", label="nataindata"),
        Creator(username="alinapak.me", label="alinapak.me", weekly=True),
    ]

    telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    instagram_username = os.getenv("INSTAGRAM_USERNAME", "").strip()
    instagram_password = os.getenv("INSTAGRAM_PASSWORD", "").strip()
    instagram_sessionid = os.getenv("INSTAGRAM_SESSIONID", "").strip()

    if not telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")
    if not instagram_sessionid and (not instagram_username or not instagram_password):
        raise RuntimeError("Set INSTAGRAM_SESSIONID or both INSTAGRAM_USERNAME and INSTAGRAM_PASSWORD")

    return Settings(
        telegram_bot_token=telegram_bot_token,
        instagram_username=instagram_username,
        instagram_password=instagram_password,
        instagram_sessionid=instagram_sessionid,
        timezone=os.getenv("TIMEZONE", DEFAULT_TZ).strip() or DEFAULT_TZ,
        daily_time=os.getenv("DAILY_TIME", DEFAULT_DAILY_TIME).strip() or DEFAULT_DAILY_TIME,
        weekly_day=os.getenv("WEEKLY_DAY", DEFAULT_WEEKLY_DAY).strip() or DEFAULT_WEEKLY_DAY,
        weekly_time=os.getenv("WEEKLY_TIME", DEFAULT_WEEKLY_TIME).strip() or DEFAULT_WEEKLY_TIME,
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
        disable_openai=os.getenv("DISABLE_OPENAI", "").strip().lower() in {"1", "true", "yes", "on"},
        max_media=int(os.getenv("MAX_MEDIA", str(DEFAULT_MAX_MEDIA))),
        headline_limit=int(os.getenv("HEADLINE_LIMIT", str(DEFAULT_HEADLINE_LIMIT))),
        creators=creators,
    )


class StateStore:
    def __init__(self, path: Path):
        self.path = path
        self.data: Dict[str, Any] = {
            "target_chat_id": None,
            "last_weekly_scan": None,
            "profiles": {},
        }
        self.load()

    def load(self) -> None:
        if self.path.exists():
            try:
                self.data.update(json.loads(self.path.read_text()))
            except Exception:
                logging.exception("Could not load state file; starting fresh")

    def save(self) -> None:
        self.path.write_text(json.dumps(self.data, indent=2, sort_keys=True))

    @property
    def target_chat_id(self) -> Optional[int]:
        chat_id = self.data.get("target_chat_id")
        return int(chat_id) if chat_id is not None else None

    @target_chat_id.setter
    def target_chat_id(self, value: Optional[int]) -> None:
        self.data["target_chat_id"] = value
        self.save()

    def profile_state(self, username: str) -> Dict[str, Any]:
        profiles = self.data.setdefault("profiles", {})
        return profiles.setdefault(username, {})

    def mark_last_seen(self, username: str, media_id: str) -> None:
        profile = self.profile_state(username)
        profile["last_seen_media_id"] = media_id
        profile["last_seen_at"] = utc_now().isoformat()
        self.save()

    def get_last_seen(self, username: str) -> Optional[str]:
        return self.profile_state(username).get("last_seen_media_id")

    def mark_weekly_scan(self, scanned_on: date) -> None:
        self.data["last_weekly_scan"] = scanned_on.isoformat()
        self.save()

    def weekly_scan_date(self) -> Optional[date]:
        raw = self.data.get("last_weekly_scan")
        if not raw:
            return None
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None


def utc_now() -> datetime:
    return datetime.now(tz=ZoneInfo("UTC"))


def local_now(tzinfo: ZoneInfo) -> datetime:
    return datetime.now(tz=tzinfo)


def parse_hhmm(value: str) -> time:
    hour_str, minute_str = value.split(":")
    return time(hour=int(hour_str), minute=int(minute_str))


def weekday_name_to_int(value: str) -> int:
    mapping = {
        "mon": 0,
        "tue": 1,
        "wed": 2,
        "thu": 3,
        "fri": 4,
        "sat": 5,
        "sun": 6,
    }
    normalized = value.strip().lower()[:3]
    if normalized not in mapping:
        raise ValueError(f"Unsupported weekday: {value}")
    return mapping[normalized]


def normalize_username(value: str) -> str:
    value = value.strip().rstrip("/")
    if value.startswith("https://www.instagram.com/"):
        value = value.removeprefix("https://www.instagram.com/")
    return value.removeprefix("@")


def is_video_media(media: Any) -> bool:
    product_type = str(getattr(media, "product_type", "") or "").lower()
    media_type = getattr(media, "media_type", None)
    return (
        bool(getattr(media, "video_url", None))
        or product_type in {"clips", "feed", "igtv"}
        or media_type in {2, 8}
    )


def media_shortcode(media: Any) -> str:
    return str(getattr(media, "code", "") or getattr(media, "shortcode", "") or getattr(media, "pk", ""))


def media_taken_at(media: Any, tzinfo: ZoneInfo) -> Optional[datetime]:
    taken_at = getattr(media, "taken_at", None)
    if not taken_at:
        return None
    if taken_at.tzinfo is None:
        return taken_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(tzinfo)
    return taken_at.astimezone(tzinfo)


def media_views(media: Any) -> Optional[int]:
    for attr in ("play_count", "video_view_count", "view_count", "view_count_total"):
        value = getattr(media, attr, None)
        if isinstance(value, int) and value >= 0:
            return value
    return None


def media_likes(media: Any) -> int:
    value = getattr(media, "like_count", 0)
    return int(value or 0)


def media_comments(media: Any) -> int:
    value = getattr(media, "comment_count", 0)
    return int(value or 0)


def media_caption(media: Any) -> str:
    caption = getattr(media, "caption_text", None) or getattr(media, "caption", None) or ""
    caption = str(caption).strip().replace("\n", " ")
    return caption[:180]


def media_url(media: Any) -> str:
    code = media_shortcode(media)
    if str(getattr(media, "product_type", "")).lower() == "clips" or is_video_media(media):
        return f"https://www.instagram.com/reel/{code}/"
    return f"https://www.instagram.com/p/{code}/"


def engagement_score(media: Any) -> float:
    views = media_views(media) or 0
    likes = media_likes(media)
    comments = media_comments(media)
    return float(views) + (likes * 0.15) + (comments * 2.5)


class InstagramService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = Client()
        self.client.delay_range = [1, 3]
        self._logged_in = False

    def login(self) -> None:
        if self._logged_in:
            return
        if self.settings.instagram_sessionid:
            self.client.login_by_sessionid(self.settings.instagram_sessionid)
        else:
            self.client.login(self.settings.instagram_username, self.settings.instagram_password)
        self._logged_in = True

    def fetch_creator(self, username: str, max_media: int) -> Dict[str, Any]:
        self.login()
        username = normalize_username(username)
        user = self.client.user_info_by_username(username)
        medias = self.client.user_medias(user.pk, amount=max_media)
        return {
            "username": username,
            "full_name": getattr(user, "full_name", "") or username,
            "medias": medias,
        }


class TrendService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.openai_client = (
            OpenAI(api_key=settings.openai_api_key)
            if settings.openai_api_key and OpenAI and not settings.disable_openai
            else None
        )

    def fetch_headlines(self, limit: int) -> List[str]:
        headlines: List[str] = []
        feeds = NEWS_FEEDS + RESEARCH_FEEDS
        for feed_url in feeds:
            try:
                parsed = feedparser.parse(feed_url)
                for entry in parsed.entries[: max(1, limit // max(1, len(feeds)) + 1)]:
                    title = str(entry.get("title", "")).strip()
                    if title and title not in headlines:
                        headlines.append(title)
                    if len(headlines) >= limit:
                        return headlines
            except Exception:
                logging.exception("Could not fetch feed %s", feed_url)

        for query_url in ARXIV_SEARCH_URLS:
            try:
                parsed = feedparser.parse(query_url)
                for entry in parsed.entries:
                    title = str(entry.get("title", "")).strip()
                    if title and title not in headlines:
                        headlines.append(f"arXiv: {title}")
                    if len(headlines) >= limit:
                        return headlines
            except Exception:
                logging.exception("Could not fetch arXiv query %s", query_url)
        return headlines

    def build_trend_brief(self, creator_report: str, headlines: List[str]) -> Dict[str, Any]:
        if self.openai_client:
            try:
                prompt = self._build_prompt(creator_report, headlines)
                response = self.openai_client.responses.create(
                    model=self.settings.openai_model,
                    input=[
                        {
                            "role": "system",
                            "content": (
                                "You are a sharp creator strategist for a Bangkok-based tech reel creator. "
                                "Write like a producer who cares about viral hooks, simple execution, and a personal-brand twist."
                            ),
                        },
                        {"role": "user", "content": prompt},
                    ],
                )
                text = (response.output_text or "").strip()
                if text:
                    return {"source": "openai", "text": text}
            except Exception as exc:
                logging.warning("OpenAI trend generation failed, falling back to heuristic mode: %s", exc)
                self.openai_client = None

        return {"source": "heuristic", "text": self._heuristic_trend(headlines)}

    def _build_prompt(self, creator_report: str, headlines: List[str]) -> str:
        headlines_text = "\n".join(f"- {headline}" for headline in headlines) if headlines else "- No live headlines available"
        return (
            "Create one actionable daily trend idea for short-form tech content.\n\n"
            "Creator context:\n"
            f"{creator_report}\n\n"
            "Recent tech headlines:\n"
            f"{headlines_text}\n\n"
            "Output format:\n"
            "Trend: <one-line trend>\n"
            "Why it works: <one line>\n"
            "Hook options:\n"
            "- <hook 1>\n"
            "- <hook 2>\n"
            "Execution twist: <one line>\n"
            "Then add one line called 'Hot take' with a sharp but useful opinion.\n"
            "Keep it concise, easy to film, creator-brand friendly, and specific to a tech audience."
        )

    def _heuristic_trend(self, headlines: List[str]) -> str:
        if headlines:
            seed = random.choice(headlines)
            return (
                f"Trend: Turn this tech headline into a plain-English reel: {seed}\n"
                f"Why it works: It feels timely, useful, and easy to remix into your own voice.\n"
                f"Hook options:\n"
                f"- Why everyone is talking about this now\n"
                f"- Here is the simple version of the latest tech move\n"
                f"Execution twist: Pair a meme-style opener with a 3-step breakdown and a one-sentence opinion.\n"
                f"Hot take: The real story is not the launch itself, it is what this changes in daily creator workflow."
            )
        return (
            "Trend: Make a 'what changed this week in tech' reel from a feature launch or paper drop.\n"
            "Why it works: It is simple, useful, and always timely.\n"
            "Hook options:\n"
            "- This new tech update is actually interesting\n"
            "- The simplest way to explain today's AI news\n"
            "Execution twist: Use a split screen with 'before / after / why it matters'.\n"
            "Hot take: Most AI news is overhyped, so the winning angle is usually the smallest practical change."
        )


class DigestBuilder:
    def __init__(self, settings: Settings, instagram: InstagramService, trends: TrendService, state: StateStore):
        self.settings = settings
        self.instagram = instagram
        self.trends = trends
        self.state = state

    def build_daily_digest(self, for_date: Optional[date] = None) -> str:
        tzinfo = self.settings.tzinfo
        now = local_now(tzinfo)
        target_date = for_date or now.date()
        lines: List[str] = []

        lines.append(f"Daily Creator Brief - {target_date.strftime('%a, %d %b %Y')} ({self.settings.timezone})")
        lines.append("")
        lines.append("Best posting windows for Bangkok today:")
        lines.append("- 08:15 to 09:15")
        lines.append("- 12:15 to 13:15")
        lines.append("- 19:30 to 21:30")
        lines.append("")
        lines.append("Accounts")
        lines.append("")

        creator_summary_lines: List[str] = []
        for creator in self.settings.creators:
            if creator.weekly:
                if target_date.weekday() != weekday_name_to_int(self.settings.weekly_day):
                    creator_summary_lines.append(f"- @{creator.username}: weekly check skipped today")
                    continue

            try:
                report = self._build_creator_report(creator, target_date)
            except Exception as exc:
                logging.exception("Could not build report for %s", creator.username)
                report = [
                    f"- @{creator.username}:",
                    f"  - Status: unavailable right now ({exc})",
                    "  - Recreate angle: use a related tech meme or a headline-based hook instead.",
                ]
            creator_summary_lines.extend(report)

        if not creator_summary_lines:
            creator_summary_lines.append("- No creator data could be loaded right now")

        lines.extend(creator_summary_lines)
        lines.append("")
        lines.append("Trend to test today")
        trend_text = self._build_trend_section(creator_summary_lines)
        lines.extend(trend_text)
        return "\n".join(lines).strip()

    def _build_creator_report(self, creator: Creator, target_date: date) -> List[str]:
        data = self.instagram.fetch_creator(creator.username, self.settings.max_media)
        medias = [media for media in data["medias"] if is_video_media(media)]
        today_medias = []
        for media in medias:
            taken = media_taken_at(media, self.settings.tzinfo)
            if taken and taken.date() == target_date:
                today_medias.append(media)

        today_medias.sort(key=lambda media: media_taken_at(media, self.settings.tzinfo) or utc_now(), reverse=True)

        lines: List[str] = []
        lines.append(f"- @{creator.username}:")

        if today_medias:
            newest = today_medias[0]
            self.state.mark_last_seen(creator.username, media_shortcode(newest))
            lines.append("  - New reel today: yes")
            lines.append(f"  - Link: {media_url(newest)}")
            caption = media_caption(newest)
            if caption:
                lines.append(f"  - Caption angle: {caption}")
            views = media_views(newest)
            metrics = []
            if views is not None:
                metrics.append(f"{views:,} views")
            metrics.append(f"{media_likes(newest):,} likes")
            metrics.append(f"{media_comments(newest):,} comments")
            lines.append(f"  - Signal: {', '.join(metrics)}")
            lines.append("  - Recreate angle: mirror the hook, then add one sharper opinion, a cleaner cut, or a more useful step-by-step payoff.")
            return lines

        viral = self._pick_viral_video(medias)
        if viral:
            self.state.mark_last_seen(creator.username, media_shortcode(viral))
            lines.append("  - New reel today: no")
            lines.append(f"  - Viral fallback: {media_url(viral)}")
            views = media_views(viral)
            metrics = []
            if views is not None:
                metrics.append(f"{views:,} views")
            metrics.append(f"{media_likes(viral):,} likes")
            metrics.append(f"{media_comments(viral):,} comments")
            lines.append(f"  - Signal: {', '.join(metrics)}")
            caption = media_caption(viral)
            if caption:
                lines.append(f"  - Why it likely worked: {caption}")
            lines.append("  - Recreate angle: borrow the structure, keep the topic, and swap in your own voice plus a more viral-friendly punchline.")
            return lines

        lines.append("  - New reel today: no")
        lines.append("  - Viral fallback: no video data found")
        lines.append("  - Recreate angle: use a simple tech-news or meme style hook today.")
        return lines

    def _pick_viral_video(self, medias: Iterable[Any]) -> Optional[Any]:
        videos = list(medias)
        if not videos:
            return None
        videos.sort(key=engagement_score, reverse=True)
        return videos[0]

    def _build_trend_section(self, creator_summary_lines: List[str]) -> List[str]:
        headlines = self.trends.fetch_headlines(self.settings.headline_limit)
        trend = self.trends.build_trend_brief("\n".join(creator_summary_lines), headlines)
        lines: List[str] = []
        lines.append(f"- Source: {trend['source']}")
        for chunk in str(trend["text"]).splitlines():
            chunk = chunk.rstrip()
            if chunk:
                lines.append(f"- {chunk}")
        return lines


def build_application(settings: Settings, state: StateStore) -> Application:
    instagram = InstagramService(settings)
    trends = TrendService(settings)
    digest = DigestBuilder(settings, instagram, trends, state)

    application = ApplicationBuilder().token(settings.telegram_bot_token).defaults(Defaults(tzinfo=settings.tzinfo)).build()
    application.bot_data["digest_builder"] = digest
    application.bot_data["settings"] = settings
    application.bot_data["state"] = state

    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(
            (
                "I am ready.\n\n"
                "Use /register to save this chat for the daily 9am Bangkok brief.\n"
                "Use /brief to test the current digest now.\n\n"
                "Suggested posting windows for Bangkok:\n"
                "- 08:15 to 09:15\n"
                "- 12:15 to 13:15\n"
                "- 19:30 to 21:30"
            )
        )

    async def register(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat = update.effective_chat
        if not chat:
            return
        state.target_chat_id = chat.id
        await update.effective_message.reply_text(
            f"Saved this chat as the daily delivery target. I will send your brief here at {settings.daily_time} {settings.timezone}."
        )

    async def brief(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await send_digest_to_chat(update.effective_chat.id, context, manual_trigger=True)

    async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = state.target_chat_id
        next_weekly = settings.weekly_day.title()
        await update.effective_message.reply_text(
            (
                f"Target chat: {chat_id or 'not registered yet'}\n"
                f"Timezone: {settings.timezone}\n"
                f"Daily send time: {settings.daily_time}\n"
                f"Weekly check for @{next(c.username for c in settings.creators if c.weekly)}: {next_weekly} at {settings.weekly_time}"
            )
        )

    async def send_digest_to_chat(chat_id: int, context: ContextTypes.DEFAULT_TYPE, manual_trigger: bool = False) -> None:
        digest_builder: DigestBuilder = context.application.bot_data["digest_builder"]
        try:
            text = await asyncio.to_thread(digest_builder.build_daily_digest)
            await context.bot.send_message(chat_id=chat_id, text=text, disable_web_page_preview=True)
        except Exception as exc:
            logging.exception("Digest generation failed")
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"Digest failed for now: {exc}\nTry again in a minute.",
            )

    async def scheduled_daily(context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = state.target_chat_id
        if not chat_id:
            logging.info("Skipping daily job because no chat is registered")
            return
        await send_digest_to_chat(chat_id, context)

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("register", register))
    application.add_handler(CommandHandler("brief", brief))
    application.add_handler(CommandHandler("status", status))

    daily_clock = parse_hhmm(settings.daily_time).replace(tzinfo=settings.tzinfo)
    application.job_queue.run_daily(scheduled_daily, time=daily_clock, name="daily_digest")
    return application


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = load_settings()
    state = StateStore(STATE_FILE)
    application = build_application(settings, state)
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
