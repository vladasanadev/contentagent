# Telegram IG Gyst Bot

This is a first-pass Telegram bot for a Bangkok-based tech creator workflow.

What it does:
- Sends a daily digest at `09:00 Asia/Bangkok`
- Checks these Instagram accounts:
  - `@galinie_codes`
  - `@mikheleva`
  - `@nastyabeggin`
  - `@nataindata`
  - `@alinapak.me` weekly
- Reports whether each account posted a new reel today
- Falls back to the most engaging recent video if nothing new posted
- Adds one extra daily trend suggestion from tech headlines

Best posting windows for Bangkok:
- `08:15-09:15`
- `12:15-13:15`
- `19:30-21:30`

## Setup

1. Install dependencies from `requirements.txt`
2. Create a `.env` file:

```env
TELEGRAM_BOT_TOKEN=your_telegram_bot_token
INSTAGRAM_SESSIONID=your_instagram_session_id
INSTAGRAM_USERNAME=
INSTAGRAM_PASSWORD=
TIMEZONE=Asia/Bangkok
DAILY_TIME=09:00
WEEKLY_DAY=mon
WEEKLY_TIME=09:00
OPENAI_API_KEY=optional_but_recommended
OPENAI_MODEL=gpt-4o-mini
```

3. Run the bot:

```bash
python telegram_ig_gyst_bot.py
```

4. Open the bot in Telegram and send:
- `/start`
- `/register`
- `/brief`

## Notes

- The Instagram client uses a login-based private API approach, which is usually more reliable than anonymous scraping for a personal MVP.
- If you have an IG session ID, use that instead of username/password.
- Keep the request rate low and use a dedicated secondary IG account.
- The viral fallback is a best-performing proxy based on views, likes, and comments. Instagram does not expose a perfect "shareability" metric, so this is the practical MVP heuristic.
- If `OPENAI_API_KEY` is set, the trend section becomes smarter and more creator-specific. Without it, the bot still works with a heuristic trend idea.
- Because the bot token and API key were shared in chat, rotate them in Telegram/OpenAI before production use, then keep the fresh values only in your local `.env`.
