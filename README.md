# 📺 Stream Bot — Universal Media Extractor

A robust, premium Telegram Bot designed to extract direct streaming links, videos, and media from almost any website, including community forums and heavily protected sites (Cloudflare).

Built with **Python 3.11+**, **python-telegram-bot**, **Playwright**, **BeautifulSoup**, and **yt-dlp**.

---

## ✨ Features

- **Multi-Layer Extraction Pipeline:**
  1. `yt-dlp` (Fast path for 1000+ supported sites)
  2. `BeautifulSoup` (Lightweight static HTML pre-check)
  3. Forum Multi-Link Filter (Extracts and ranks multiple mirror links)
  4. `Playwright` (Headless browser network sniffing for dynamic JS sites)
  5. `curl_cffi` / `FlareSolverr` (Bypasses Cloudflare / TLS fingerprinting)
  6. Behaviour Simulation (Human-like scrolling/clicks for Turnstile)
- **Auto-Monitoring (Scheduler):** Monitors subscribed websites every 5 hours, detects new posts (via RSS or HTML scraping), and pushes updates.
- **Timezone Safe:** Hardcoded to `Asia/Kolkata` (IST) to prevent date-mismatch bugs.
- **Premium UI:** Beautifully formatted HTML messages, inline keyboards, and smart link chunking.
- **VPS Ready:** Includes Squid Proxy setup script, systemd services, and backup scripts.
- **Zero Hardcoded Credentials:** Fully relies on `.env` variables.

---

## 🚀 Quick Start (Local Development)

### 1. Prerequisites
- Python 3.11+
- `ffmpeg` (Required for merging HLS/m3u8 streams)
- Git

### 2. Clone & Setup
```bash
git clone https://github.com/yourusername/stream-bot.git
cd stream-bot

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Install Playwright browsers
playwright install chromium
playwright install-deps chromium  # Linux only