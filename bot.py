import argparse
import html
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import feedparser
import requests
from dotenv import load_dotenv

load_dotenv()

# ====================== CONFIG ======================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "3600"))  # Default: 1 hour
MAX_RESULTS_PER_TERM = int(os.getenv("MAX_RESULTS_PER_TERM", "2"))
MAX_WORLD_ALERTS = int(os.getenv("MAX_WORLD_ALERTS", "6"))
MAX_SL_ALERTS = int(os.getenv("MAX_SL_ALERTS", "5"))
ENABLE_X_FEEDS = os.getenv("ENABLE_X_FEEDS", "true").lower() in ("1", "true", "yes")

STATE_FILE = Path(__file__).parent / "seen_alerts.json"
REQUEST_TIMEOUT = 12
USER_AGENT = "Mozilla/5.0 (compatible; THRX-CyberAlertBot/2.0)"
# ====================================================

# World cyber & hacking search terms (Google News RSS)
WORLD_SEARCH_TERMS = [
    "cyber attack",
    "data breach",
    "ransomware attack",
    "zero-day vulnerability",
    "critical CVE exploit",
    "hacked database leak",
    "APT cyber espionage",
    "malware campaign",
]

# Sri Lanka cyber incident search terms (Google News RSS)
SRI_LANKA_SEARCH_TERMS = [
    "Sri Lanka data breach",
    "Sri Lanka cyber attack",
    "Sri Lanka ransomware",
    "Sri Lanka hacked",
    "Sri Lanka CERT",
    "SLCERT",
    "LankaPay breach",
    "health.gov.lk",
    "Sri Lanka immigration breach",
    "gov.lk hacked",
    "Sri Lanka phishing",
    "Sri Lanka bank cyber",
]

# Direct world cybersecurity RSS feeds (fast, reliable, no API key needed)
WORLD_RSS_FEEDS = [
    ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews"),
    ("BleepingComputer", "https://www.bleepingcomputer.com/feed/"),
    ("CISA Advisories", "https://www.cisa.gov/cybersecurity-advisories/all.xml"),
]

# X (Twitter) cybersecurity accounts fetched via public Nitter RSS mirrors (no X API needed)
_env_x_accounts = os.getenv("X_ACCOUNTS", "").strip()
X_ACCOUNTS = (
    [a.strip().lstrip("@") for a in _env_x_accounts.split(",") if a.strip()]
    if _env_x_accounts
    else [
        "TheHackersNews",
        "BleepingComputer",
        "vxunderground",
        "DailyDarkWeb",
        "FalconFeedsio",
        "ransomfeednews",
        "hackmanac",
    ]
)

# Public Nitter RSS instances (tried in order; customize via NITTER_INSTANCES in .env)
_env_nitter = os.getenv("NITTER_INSTANCES", "").strip()
NITTER_INSTANCES = (
    [u.strip().rstrip("/") for u in _env_nitter.split(",") if u.strip()]
    if _env_nitter
    else [
        "https://nitter.net",
        "https://nitter.poast.org",
        "https://xcancel.com",
    ]
)


def load_seen_alerts() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return set(data if isinstance(data, list) else [])
    except (json.JSONDecodeError, OSError):
        return set()


def save_seen_alerts(seen: set[str]) -> None:
    trimmed = list(seen)[-1500:]
    STATE_FILE.write_text(json.dumps(trimmed, indent=2), encoding="utf-8")


def clean_text(text: str) -> str:
    """Collapse whitespace and strip HTML tags from feed titles."""
    no_tags = re.sub(r"<[^>]+>", "", text or "")
    return re.sub(r"\s+", " ", html.unescape(no_tags)).strip()


def to_x_url(link: str) -> str:
    """Rewrite a Nitter/mirror URL back to x.com so users open it directly on X."""
    parsed = urlparse(link)
    if parsed.path and parsed.netloc:
        return f"https://x.com{parsed.path}"
    return link


def send_telegram_message(text: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False

    # Telegram enforces a 4096-char limit per message
    if len(text) > 4090:
        text = text[:4085] + "\n…"

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        print("[Telegram] Alert sent successfully.")
        return True
    except requests.RequestException as e:
        print(f"[Telegram] Failed to send message: {e}")
        return False


def send_discord_message(content: str | None = None, embeds: list[dict] | None = None) -> bool:
    if not DISCORD_WEBHOOK_URL:
        return False

    payload: dict = {}
    if content:
        payload["content"] = content
    if embeds:
        payload["embeds"] = embeds[:10]

    try:
        resp = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        print("[Discord] Alert sent successfully.")
        return True
    except requests.RequestException as e:
        print(f"[Discord] Failed to send message: {e}")
        return False


def fetch_rss_feed(url: str, source: str, limit: int = 3, rewrite_to_x: bool = False) -> list[dict]:
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        feed = feedparser.parse(resp.content)
    except requests.RequestException as e:
        print(f"[RSS] Failed to fetch {source}: {e}")
        return []

    results = []
    for entry in feed.entries[:limit]:
        link = entry.get("link", "").strip()
        title = clean_text(entry.get("title", "Untitled"))
        published = entry.get("published", entry.get("updated", "Unknown date")).strip()
        if not link or not title:
            continue
        if rewrite_to_x:
            link = to_x_url(link)
        results.append(
            {
                "title": title[:180],
                "link": link,
                "published": published,
                "source": source,
            }
        )
    return results


def get_google_news(query: str) -> list[dict]:
    """Fetch recent news articles from Google News RSS."""
    encoded_query = quote_plus(query)
    url = f"https://news.google.com/rss/search?q={encoded_query}&hl=en-US&gl=US&ceid=US:en"
    return fetch_rss_feed(url, source=f"News: {query}", limit=MAX_RESULTS_PER_TERM)


def get_x_hacking_news() -> list[dict]:
    """Fetch latest posts from cybersecurity X accounts via public Nitter RSS (no X API needed)."""
    if not ENABLE_X_FEEDS or not X_ACCOUNTS or not NITTER_INSTANCES:
        return []

    results: list[dict] = []
    working_instance: str | None = None

    for account in X_ACCOUNTS:
        instances_to_try = (
            [working_instance] + [i for i in NITTER_INSTANCES if i != working_instance]
            if working_instance
            else NITTER_INSTANCES
        )
        fetched = []
        for instance in instances_to_try:
            rss_url = f"{instance}/{account}/rss"
            fetched = fetch_rss_feed(
                rss_url,
                source=f"X @{account}",
                limit=2,
                rewrite_to_x=True,
            )
            if fetched:
                working_instance = instance
                break
        results.extend(fetched)

    return results


def collect_world_alerts(seen: set[str]) -> list[dict]:
    collected: list[dict] = []
    batch_links: set[str] = set()

    def add_items(items: list[dict]) -> None:
        for item in items:
            link = item["link"]
            if link not in seen and link not in batch_links:
                batch_links.add(link)
                collected.append(item)

    # 1. X (Twitter) hacking news via Nitter RSS mirrors
    add_items(get_x_hacking_news())

    # 2. Top direct cybersecurity RSS feeds
    for name, feed_url in WORLD_RSS_FEEDS:
        add_items(fetch_rss_feed(feed_url, source=name, limit=2))

    # 3. Google News RSS for world cyber search terms
    for term in WORLD_SEARCH_TERMS:
        add_items(get_google_news(term))

    return collected[:MAX_WORLD_ALERTS]


def collect_sri_lanka_alerts(seen: set[str]) -> list[dict]:
    collected: list[dict] = []
    batch_links: set[str] = set()

    for term in SRI_LANKA_SEARCH_TERMS:
        for item in get_google_news(term):
            link = item["link"]
            if link not in seen and link not in batch_links:
                batch_links.add(link)
                collected.append(item)

    return collected[:MAX_SL_ALERTS]


def format_telegram_digest(
    world_alerts: list[dict], sl_alerts: list[dict], timestamp: str
) -> str:
    sections: list[str] = ["<b>🚨 Cyber Threat Intelligence Digest</b>"]

    # 1. World cyber & hacking news FIRST
    world_lines = ["<b>🌍 World Cyber &amp; Hacking News</b>"]
    if world_alerts:
        for item in world_alerts:
            safe_title = html.escape(item["title"])
            safe_link = html.escape(item["link"], quote=True)
            safe_source = html.escape(item["source"])
            safe_pub = html.escape(item["published"])
            world_lines.append(
                f'• <b><a href="{safe_link}">{safe_title}</a></b>\n'
                f"  <i>{safe_source}</i> • {safe_pub}"
            )
    else:
        world_lines.append("<i>No new world alerts this cycle.</i>")
    sections.append("\n".join(world_lines))

    # 2. Sri Lanka cyber alerts SECOND
    sl_lines = ["<b>🇱🇰 Sri Lanka Cyber Security Alerts</b>"]
    if sl_alerts:
        for item in sl_alerts:
            safe_title = html.escape(item["title"])
            safe_link = html.escape(item["link"], quote=True)
            safe_source = html.escape(item["source"])
            safe_pub = html.escape(item["published"])
            sl_lines.append(
                f'• <b><a href="{safe_link}">{safe_title}</a></b>\n'
                f"  <i>{safe_source}</i> • {safe_pub}"
            )
    else:
        sl_lines.append("<i>No new Sri Lanka alerts this cycle.</i>")
    sections.append("\n".join(sl_lines))

    sections.append(f"⏰ Checked at: {timestamp}")
    return "\n\n".join(sections)


def _build_discord_fields(alerts: list[dict]) -> list[dict]:
    fields = []
    for item in alerts:
        title = item["title"][:250]
        value = f"[Read more]({item['link']})\n🕒 {item['published']} • `{item['source']}`"
        fields.append({"name": title, "value": value[:1024], "inline": False})
    return fields[:25]


def format_discord_embeds(
    world_alerts: list[dict], sl_alerts: list[dict], timestamp: str
) -> list[dict]:
    now_iso = datetime.now(timezone.utc).isoformat()

    # Embed 1: World Cyber & Hacking News (FIRST)
    world_embed: dict = {
        "title": "🌍 World Cyber & Hacking News",
        "color": 0xE67E22,  # Orange accent
        "timestamp": now_iso,
    }
    if world_alerts:
        world_embed["fields"] = _build_discord_fields(world_alerts)
    else:
        world_embed["description"] = "_No new world alerts this cycle._"

    # Embed 2: Sri Lanka Cyber Security Alerts (SECOND)
    sl_embed: dict = {
        "title": "🇱🇰 Sri Lanka Cyber Security Alerts",
        "color": 0xE74C3C,  # Red alert accent
        "footer": {"text": f"THRX Threat Monitor • Checked at {timestamp}"},
        "timestamp": now_iso,
    }
    if sl_alerts:
        sl_embed["fields"] = _build_discord_fields(sl_alerts)
    else:
        sl_embed["description"] = "_No new Sri Lanka alerts this cycle._"

    # Both embeds are sent together in ONE Discord message
    return [world_embed, sl_embed]


def check_for_alerts(seen: set[str]) -> set[str]:
    world_alerts = collect_world_alerts(seen)
    sl_alerts = collect_sri_lanka_alerts(seen)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    if not world_alerts and not sl_alerts:
        print(f"[{now_str}] No new alerts found.")
        return seen

    telegram_ok = send_telegram_message(
        format_telegram_digest(world_alerts, sl_alerts, now_str)
    )
    discord_ok = send_discord_message(
        content="🚨 **Cyber Threat Intelligence Digest**",
        embeds=format_discord_embeds(world_alerts, sl_alerts, now_str),
    )

    if telegram_ok or discord_ok:
        for item in world_alerts + sl_alerts:
            seen.add(item["link"])
        save_seen_alerts(seen)
    else:
        print(
            f"[{now_str}] Alert delivery failed on all configured channels; will retry next cycle."
        )

    return seen


def send_startup_notification() -> None:
    send_telegram_message(
        "🟢 <b>THRX Cyber Alert Bot is now online!</b>\n"
        f"Monitoring World ({len(WORLD_SEARCH_TERMS)} keywords + X/RSS feeds) "
        f"and Sri Lanka ({len(SRI_LANKA_SEARCH_TERMS)} keywords)."
    )
    send_discord_message(
        embeds=[
            {
                "title": "🟢 THRX Cyber Alert Bot Online",
                "description": (
                    f"Monitoring **World** ({len(WORLD_SEARCH_TERMS)} keywords + "
                    f"{len(WORLD_RSS_FEEDS)} RSS + {len(X_ACCOUNTS)} X accounts) and "
                    f"**Sri Lanka** ({len(SRI_LANKA_SEARCH_TERMS)} keywords) "
                    f"every {CHECK_INTERVAL}s."
                ),
                "color": 0x2ECC71,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="THRX World & Sri Lanka Cyber Threat Alert Bot")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single alert check and exit (useful for testing or cron).",
    )
    args = parser.parse_args()

    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID) and not DISCORD_WEBHOOK_URL:
        raise SystemExit(
            "Error: Configure at least one alert channel in .env "
            "(TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID and/or DISCORD_WEBHOOK_URL)."
        )

    seen = load_seen_alerts()

    if args.once:
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M')}] Running single check...")
        check_for_alerts(seen)
        return

    send_startup_notification()

    while True:
        try:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M')}] Checking for new alerts...")
            seen = check_for_alerts(seen)
        except Exception as e:
            print(f"Error during check cycle: {e}")

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
