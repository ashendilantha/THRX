# THRX — World & Sri Lanka Cyber Threat Alert Bot

Monitors global and Sri Lankan cybersecurity news and sends a **single combined digest** (World Cyber & Hacking News first, followed by Sri Lanka Cyber Security Alerts) to **Telegram** and **Discord**.

## Sources
- **🌍 World Cyber & Hacking News:**
  - **X (Twitter) without an API key** via public Nitter RSS mirrors (`@TheHackersNews`, `@BleepingComputer`, `@vxunderground`, `@DailyDarkWeb`, `@FalconFeedsio`, `@ransomfeednews`, `@hackmanac`), with automatic instance fallback and links rewritten to `https://x.com/...`
  - **Direct Cyber RSS Feeds:** The Hacker News, BleepingComputer, and CISA Advisories
  - **Google News RSS:** Global ransomware, zero-day, CVE, APT, and data breach keywords
- **🇱🇰 Sri Lanka Cyber Security Alerts:**
  - **Google News RSS:** Sri Lanka data breach, cyber attack, ransomware, CERT/SLCERT, LankaPay, `health.gov.lk`, `gov.lk`, immigration, phishing, and banking cyber keywords

## Setup

1. **Install dependencies:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Configure environment variables:**
   ```bash
   cp .env.example .env
   ```
   Edit `.env` and fill in your credentials:
   - **Telegram:** Get `TELEGRAM_BOT_TOKEN` from `@BotFather` and `TELEGRAM_CHAT_ID` from `@userinfobot`.
   - **Discord:** In your Discord server, go to **Channel Settings → Integrations → Webhooks → New Webhook**, copy the URL, and set `DISCORD_WEBHOOK_URL`.

3. **Run the bot:**
   - **Single test run:**
     ```bash
     python bot.py --once
     ```
   - **Continuous monitoring:**
     ```bash
     python bot.py
     ```
