import argparse
import calendar
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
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

CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "7200"))  # Default: 2 hours (7200s)
ALERT_WINDOW_HOURS = float(os.getenv("ALERT_WINDOW_HOURS", "2.15"))  # 2h + 9m cron buffer
SUMMARY_WINDOW_HOURS = float(os.getenv("SUMMARY_WINDOW_HOURS", "24"))

MAX_RESULTS_PER_TERM = int(os.getenv("MAX_RESULTS_PER_TERM", "5"))
MAX_WORLD_ALERTS = int(os.getenv("MAX_WORLD_ALERTS", "6"))
MAX_SL_ALERTS = int(os.getenv("MAX_SL_ALERTS", "5"))
MAX_SUMMARY_WORLD = int(os.getenv("MAX_SUMMARY_WORLD", "12"))
MAX_SUMMARY_SL = int(os.getenv("MAX_SUMMARY_SL", "8"))

ENABLE_X_FEEDS = os.getenv("ENABLE_X_FEEDS", "true").lower() in ("1", "true", "yes")

STATE_FILE = Path(__file__).parent / "seen_alerts.json"
REQUEST_TIMEOUT = 12
USER_AGENT = "Mozilla/5.0 (compatible; THRX-CyberAlertBot/3.0)"
SL_TZ = timezone(timedelta(hours=5, minutes=30), name="SLST")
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
    ("HackRead", "https://hackread.com/feed/"),
    ("GBHackers", "https://gbhackers.com/feed/"),
    ("Dark Reading", "https://www.darkreading.com/rss.xml"),
    ("SecurityWeek", "https://feeds.feedburner.com/securityweek"),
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

# Public Nitter RSS instances (optional; set NITTER_INSTANCES in .env if you have a working mirror)
_env_nitter = os.getenv("NITTER_INSTANCES", "").strip()
NITTER_INSTANCES = (
    [u.strip().rstrip("/") for u in _env_nitter.split(",") if u.strip()]
    if _env_nitter
    else []
)


def now_sl() -> datetime:
    return datetime.now(SL_TZ)


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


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


def parse_entry_datetime(entry) -> datetime | None:
    parsed_time = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed_time:
        return None
    try:
        return datetime.fromtimestamp(calendar.timegm(parsed_time), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def load_seen_state() -> dict[str, set[str]]:
    if not STATE_FILE.exists():
        return {"links": set(), "titles": set()}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        # Backward compatibility with old list format
        if isinstance(data, list):
            return {"links": set(data), "titles": set()}
        if isinstance(data, dict):
            return {
                "links": set(data.get("links", [])),
                "titles": set(data.get("titles", [])),
            }
    except (json.JSONDecodeError, OSError):
        pass
    return {"links": set(), "titles": set()}


def save_seen_state(seen: dict[str, set[str]]) -> None:
    payload = {
        "links": list(seen["links"])[-2000:],
        "titles": list(seen["titles"])[-2000:],
    }
    STATE_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def send_telegram_message(text: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[Telegram] Skipped (TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is empty).")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        if not resp.ok:
            print(f"[Telegram] API error {resp.status_code}: {resp.text}")
            return False
        print("[Telegram] Alert sent successfully.")
        return True
    except requests.RequestException as e:
        print(f"[Telegram] Request failed: {e}")
        return False


def send_telegram_chunks(header: str, blocks: list[str], footer: str) -> bool:
    """Send HTML blocks to Telegram, cleanly splitting across messages without breaking tags."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[Telegram] Skipped (TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is empty).")
        return False

    max_len = 3900
    messages: list[str] = []
    current = header

    for block in blocks:
        candidate = f"{current}\n\n{block}"
        if len(candidate) > max_len and current != header:
            messages.append(current)
            current = f"{header} (cont.)\n\n{block}"
        else:
            current = candidate

    if len(f"{current}\n\n{footer}") <= max_len:
        messages.append(f"{current}\n\n{footer}")
    else:
        messages.append(current)
        messages.append(footer)

    all_ok = True
    for msg in messages:
        if not send_telegram_message(msg):
            all_ok = False
        if len(messages) > 1:
            time.sleep(0.5)
    return all_ok


def send_discord_message(content: str | None = None, embeds: list[dict] | None = None) -> bool:
    if not DISCORD_WEBHOOK_URL:
        print("[Discord] Skipped (DISCORD_WEBHOOK_URL is empty).")
        return False

    payload: dict = {}
    if content:
        payload["content"] = content
    if embeds:
        payload["embeds"] = embeds[:10]

    try:
        resp = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=REQUEST_TIMEOUT)
        if not resp.ok:
            print(f"[Discord] API error {resp.status_code}: {resp.text}")
            return False
        print("[Discord] Alert sent successfully.")
        return True
    except requests.RequestException as e:
        print(f"[Discord] Request failed: {e}")
        return False


def fetch_rss_feed(
    url: str,
    source: str,
    limit: int = 5,
    rewrite_to_x: bool = False,
    max_age_hours: float | None = None,
) -> list[dict]:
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

    cutoff = (
        datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
        if max_age_hours is not None
        else None
    )

    results = []
    for entry in feed.entries[:limit]:
        link = entry.get("link", "").strip()
        title = clean_text(entry.get("title", ""))
        if not link or not title:
            continue

        pub_dt = parse_entry_datetime(entry)
        if cutoff is not None:
            # Strict freshness check: skip old or undated items
            if pub_dt is None or pub_dt < cutoff:
                continue

        if rewrite_to_x:
            link = to_x_url(link)

        pub_display = (
            pub_dt.astimezone(SL_TZ).strftime("%b %d, %I:%M %p SLST")
            if pub_dt
            else entry.get("published", "Unknown date").strip()
        )
        results.append(
            {
                "title": title[:180],
                "link": link,
                "published": pub_display,
                "timestamp": pub_dt.timestamp() if pub_dt else 0.0,
                "source": source,
            }
        )
    return results


def get_google_news(query: str, max_age_hours: float | None = None) -> list[dict]:
    """Fetch recent news articles from Google News RSS."""
    # Hint Google News to prioritize recent articles when filtering by hours
    query_with_recency = query
    if max_age_hours is not None and max_age_hours <= 24:
        query_with_recency = f"{query} when:1d"

    encoded_query = quote_plus(query_with_recency)
    url = f"https://news.google.com/rss/search?q={encoded_query}&hl=en-US&gl=US&ceid=US:en"
    results = fetch_rss_feed(
        url,
        source=f"News: {query}",
        limit=MAX_RESULTS_PER_TERM,
        max_age_hours=max_age_hours,
    )
    time.sleep(0.5)  # Gentle pacing to avoid Google News 429 rate limits
    return results


def get_x_hacking_news(max_age_hours: float | None = None) -> list[dict]:
    """Fetch latest posts from cybersecurity X accounts via Nitter RSS (no X API needed)."""
    if not ENABLE_X_FEEDS or not X_ACCOUNTS or not NITTER_INSTANCES:
        return []

    results: list[dict] = []
    working_instance: str | None = None
    failed_instances: set[str] = set()

    for account in X_ACCOUNTS:
        candidates = [i for i in NITTER_INSTANCES if i not in failed_instances]
        if not candidates:
            break
        if working_instance and working_instance in candidates:
            candidates = [working_instance] + [i for i in candidates if i != working_instance]

        for instance in candidates:
            rss_url = f"{instance}/{account}/rss"
            fetched = fetch_rss_feed(
                rss_url,
                source=f"X @{account}",
                limit=5,
                rewrite_to_x=True,
                max_age_hours=max_age_hours,
            )
            if fetched:
                working_instance = instance
                results.extend(fetched)
                break
            failed_instances.add(instance)

    return results


def _dedupe_and_sort(
    items: list[dict],
    seen: dict[str, set[str]] | None,
    max_items: int,
) -> list[dict]:
    unique: list[dict] = []
    batch_links: set[str] = set()
    batch_titles: set[str] = set()

    # Sort newest first
    sorted_items = sorted(items, key=lambda x: x["timestamp"], reverse=True)

    for item in sorted_items:
        link = item["link"]
        norm_title = normalize_title(item["title"])

        if seen is not None and (link in seen["links"] or norm_title in seen["titles"]):
            continue
        if link in batch_links or norm_title in batch_titles:
            continue

        batch_links.add(link)
        batch_titles.add(norm_title)
        unique.append(item)
        if len(unique) >= max_items:
            break

    return unique


def collect_world_alerts(
    seen: dict[str, set[str]] | None,
    max_age_hours: float,
    max_items: int,
) -> list[dict]:
    raw: list[dict] = []

    # 1. X (Twitter) hacking news via Nitter RSS mirrors
    raw.extend(get_x_hacking_news(max_age_hours=max_age_hours))

    # 2. Direct cybersecurity RSS feeds
    for name, feed_url in WORLD_RSS_FEEDS:
        raw.extend(fetch_rss_feed(feed_url, source=name, limit=8, max_age_hours=max_age_hours))

    # 3. Google News RSS for world cyber search terms
    for term in WORLD_SEARCH_TERMS:
        raw.extend(get_google_news(term, max_age_hours=max_age_hours))

    return _dedupe_and_sort(raw, seen=seen, max_items=max_items)


def collect_sri_lanka_alerts(
    seen: dict[str, set[str]] | None,
    max_age_hours: float,
    max_items: int,
) -> list[dict]:
    raw: list[dict] = []
    for term in SRI_LANKA_SEARCH_TERMS:
        raw.extend(get_google_news(term, max_age_hours=max_age_hours))

    return _dedupe_and_sort(raw, seen=seen, max_items=max_items)


def _format_telegram_item(item: dict) -> str:
    safe_title = html.escape(item["title"])
    safe_link = html.escape(item["link"], quote=True)
    safe_source = html.escape(item["source"])
    safe_pub = html.escape(item["published"])
    return f'• <b><a href="{safe_link}">{safe_title}</a></b>\n  <i>{safe_source}</i> • {safe_pub}'


def _build_telegram_blocks(world_alerts: list[dict], sl_alerts: list[dict]) -> list[str]:
    blocks: list[str] = ["<b>🌍 World Cyber &amp; Hacking News</b>"]
    if world_alerts:
        blocks.extend(_format_telegram_item(item) for item in world_alerts)
    else:
        blocks.append("<i>No new world alerts in this window.</i>")

    blocks.append("<b>🇱🇰 Sri Lanka Cyber Security Alerts</b>")
    if sl_alerts:
        blocks.extend(_format_telegram_item(item) for item in sl_alerts)
    else:
        blocks.append("<i>No new Sri Lanka alerts in this window.</i>")

    return blocks


def _build_discord_fields(alerts: list[dict], max_total_chars: int = 2400) -> list[dict]:
    fields: list[dict] = []
    total = 0
    for item in alerts:
        title = item["title"][:250]
        value = f"[Read more]({item['link']})\n🕒 {item['published']} • `{item['source']}`"[:1024]
        if total + len(title) + len(value) > max_total_chars:
            break
        fields.append({"name": title, "value": value, "inline": False})
        total += len(title) + len(value)
        if len(fields) >= 25:
            break
    return fields


def format_discord_embeds(
    world_alerts: list[dict],
    sl_alerts: list[dict],
    timestamp: str,
    world_title: str = "🌍 World Cyber & Hacking News",
    sl_title: str = "🇱🇰 Sri Lanka Cyber Security Alerts",
    world_color: int = 0xE67E22,
    sl_color: int = 0xE74C3C,
) -> list[dict]:
    now_iso = datetime.now(timezone.utc).isoformat()

    world_embed: dict = {
        "title": world_title,
        "color": world_color,
        "timestamp": now_iso,
    }
    if world_alerts:
        world_embed["fields"] = _build_discord_fields(world_alerts, max_total_chars=2600)
    else:
        world_embed["description"] = "_No new world alerts in this window._"

    sl_embed: dict = {
        "title": sl_title,
        "color": sl_color,
        "footer": {"text": f"THRX Threat Monitor • {timestamp}"},
        "timestamp": now_iso,
    }
    if sl_alerts:
        sl_embed["fields"] = _build_discord_fields(sl_alerts, max_total_chars=2600)
    else:
        sl_embed["description"] = "_No new Sri Lanka alerts in this window._"

    return [world_embed, sl_embed]


def run_two_hour_alerts(seen: dict[str, set[str]]) -> dict[str, set[str]]:
    """Fetch only NEW alerts from the last 2 hours that were never sent before."""
    world_alerts = collect_world_alerts(
        seen=seen,
        max_age_hours=ALERT_WINDOW_HOURS,
        max_items=MAX_WORLD_ALERTS,
    )
    sl_alerts = collect_sri_lanka_alerts(
        seen=seen,
        max_age_hours=ALERT_WINDOW_HOURS,
        max_items=MAX_SL_ALERTS,
    )

    now_str = now_sl().strftime("%Y-%m-%d %I:%M %p SLST")

    if not world_alerts and not sl_alerts:
        print(f"[{now_str}] No new alerts in the last 2 hours.")
        return seen

    telegram_ok = send_telegram_chunks(
        header="<b>🚨 2-Hour Cyber Threat Alert</b>",
        blocks=_build_telegram_blocks(world_alerts, sl_alerts),
        footer=f"⏰ Checked at: {now_str}",
    )
    discord_ok = send_discord_message(
        content="🚨 **2-Hour Cyber Threat Alert**",
        embeds=format_discord_embeds(world_alerts, sl_alerts, now_str),
    )

    if telegram_ok or discord_ok:
        for item in world_alerts + sl_alerts:
            seen["links"].add(item["link"])
            seen["titles"].add(normalize_title(item["title"]))
        save_seen_state(seen)
    else:
        print(f"[{now_str}] Alert delivery failed on all configured channels; will retry next cycle.")

    return seen


def run_daily_summary() -> None:
    """Send the 8:00 AM / 8:00 PM full day summary of World & Sri Lanka cyber news."""
    current = now_sl()
    edition = "Morning" if current.hour < 14 else "Evening"
    now_str = current.strftime("%Y-%m-%d %I:%M %p SLST")

    world_alerts = collect_world_alerts(
        seen=None,
        max_age_hours=SUMMARY_WINDOW_HOURS,
        max_items=MAX_SUMMARY_WORLD,
    )
    sl_alerts = collect_sri_lanka_alerts(
        seen=None,
        max_age_hours=SUMMARY_WINDOW_HOURS,
        max_items=MAX_SUMMARY_SL,
    )

    header = f"<b>📊 Daily Cyber &amp; Hacking World Summary ({edition} Edition)</b>"
    stats_footer = (
        f"📈 Summary: {len(world_alerts)} World • {len(sl_alerts)} Sri Lanka (last 24h)\n"
        f"⏰ {now_str}"
    )

    send_telegram_chunks(
        header=header,
        blocks=_build_telegram_blocks(world_alerts, sl_alerts),
        footer=stats_footer,
    )
    send_discord_message(
        content=f"📊 **Daily Cyber & Hacking World Summary — {edition} Edition**",
        embeds=format_discord_embeds(
            world_alerts,
            sl_alerts,
            timestamp=f"{edition} Summary • {now_str}",
            world_title=f"🌍 World Cyber & Hacking Summary ({len(world_alerts)})",
            sl_title=f"🇱🇰 Sri Lanka Cyber Summary ({len(sl_alerts)})",
            world_color=0x3498DB,  # Blue for daily summary
            sl_color=0x9B59B6,     # Purple for Sri Lanka summary
        ),
    )


def run_connection_test() -> None:
    now_str = now_sl().strftime("%Y-%m-%d %I:%M %p SLST")
    print("Testing Telegram and Discord delivery...")
    tg_ok = send_telegram_message(
        f"✅ <b>THRX Bot Test</b>\nTelegram connection is working!\n⏰ {now_str}"
    )
    dc_ok = send_discord_message(
        content=f"✅ **THRX Bot Test** — Discord connection is working! (`{now_str}`)"
    )
    print(f"Results -> Telegram: {'OK' if tg_ok else 'FAILED'} | Discord: {'OK' if dc_ok else 'FAILED'}")


def send_startup_notification() -> None:
    send_telegram_message(
        "🟢 <b>THRX Cyber Alert Bot is now online!</b>\n"
        f"Checking every {CHECK_INTERVAL // 3600}h for new World &amp; Sri Lanka cyber threats."
    )
    send_discord_message(
        embeds=[
            {
                "title": "🟢 THRX Cyber Alert Bot Online",
                "description": (
                    f"Checking every **{CHECK_INTERVAL // 3600}h** for fresh World & Sri Lanka "
                    "cybersecurity alerts."
                ),
                "color": 0x2ECC71,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="THRX World & Sri Lanka Cyber Threat Alert Bot")
    parser.add_argument(
        "--mode",
        choices=["alerts", "summary", "test"],
        default=None,
        help="'alerts' for 2-hour new alerts, 'summary' for 8AM/8PM daily digest, 'test' to verify Telegram & Discord.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Alias for '--mode alerts' (run a single 2-hour alert check and exit).",
    )
    args = parser.parse_args()

    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID) and not DISCORD_WEBHOOK_URL:
        raise SystemExit(
            "Error: Configure at least one alert channel in .env "
            "(TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID and/or DISCORD_WEBHOOK_URL)."
        )

    mode = args.mode or ("alerts" if args.once else None)

    if mode == "test":
        run_connection_test()
        return

    if mode == "summary":
        print(f"[{now_sl().strftime('%Y-%m-%d %H:%M SLST')}] Generating daily summary...")
        run_daily_summary()
        return

    seen = load_seen_state()

    if mode == "alerts":
        print(f"[{now_sl().strftime('%Y-%m-%d %H:%M SLST')}] Running 2-hour alert check...")
        run_two_hour_alerts(seen)
        return

    send_startup_notification()

    while True:
        try:
            print(f"[{now_sl().strftime('%Y-%m-%d %H:%M SLST')}] Checking for new alerts...")
            seen = run_two_hour_alerts(seen)
        except Exception as e:
            print(f"Error during check cycle: {e}")

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
