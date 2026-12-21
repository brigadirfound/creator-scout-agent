# Creator Scout Agent

[![CI](https://github.com/brigadirfound/creator-scout-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/brigadirfound/creator-scout-agent/actions/workflows/ci.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-0%20external-2EA44F)
![Evals](https://img.shields.io/badge/agent%20evals-5%2F5%20PASS-2EA44F)
![License](https://img.shields.io/badge/license-MIT-blue)

Autonomous AI research agent for discovering, auditing, and shortlisting **YouTube / Shorts creators** and **Telegram channels** for performance ad campaigns, complete with a **bilingual (RU/EN) local web dashboard**, **SQLite persistent memory**, ready-to-paste outreach DMs, and an **automated eval suite (5/5 PASS)**.

![Creator Scout Agent Dashboard](docs/dashboard.png)

## Verified Live Production Benchmark (Zero Paid APIs)
On a real `--live` production run across public YouTube and Telegram channels (Dec 2026):
- **80 live channels audited in ~2 minutes** (without any paid API keys)
- **10 botted/dead channels** automatically detected and added to the SQLite blocklist
- **31 healthy target channels** qualified and scored
- **12 direct outreach contacts** (6 Telegram handles + 6 business emails) extracted automatically from channel bios

Built with **pure Python 3 standard library + SQLite** (zero external runtime dependencies):
- **Orchestration loop:** `Plan -> Discover -> Memory Filter -> Platform-Aware Anti-Fraud Audit -> LLM Scoring -> Self-Check / Query Expansion Retry -> Human Decision Checkpoint`.
- **Two live zero-API-key data sources:**
  - **YouTube / Shorts (`youtube_tool.py`):** fetches public search results, channel RSS feeds, real subscriber counts, real `@handle`s, and auto-extracts Telegram & email business contacts from channel bios.
  - **Telegram Channels (`telegram_tool.py`):** parses official public `t.me/s/<channel>` previews for real subscriber counts, recent post views, ERR (reach-to-subscriber ratio), admin ad contacts, and graph-crawls linked channels on retry iterations.
- **Interactive Local Web Dashboard (`web.py`):** launch on `http://127.0.0.1:8000` with 1-click presets, live agent execution trace, `Approve / Reject / Blocklist` buttons wired directly to SQLite, Google Sheets CSV download, Telegram digest copy, and live Eval Scorecard.
- **Deterministic anti-fraud + CPM economics:** catches dead subscriber bases, purchased views with near-zero engagement, zero-comment click-farms, single viral-spike distortion, dead Telegram channels (`ERR < 5%`), and artificially boosted Telegram views (`ERR > 180%`).
- **Automated evals & CI:** 5 benchmark scenarios (`evals/run_evals.py`) + unit/HTTP integration tests run automatically via GitHub Actions.

## Quickstart

### 1. Launch Interactive Web Dashboard (recommended)
```bash
python web.py
```
Open `http://127.0.0.1:8000` in your browser. Use the 1-click presets (`YT Gaming Demo`, `TG Channels Demo`, `Live YouTube CS2`, `Live TG AI/iGaming`), inspect the agent's trace, approve or blocklist creators into SQLite, download CSV, or run the full Eval Suite right from the UI.

### 2. CLI: Offline Demos (no API keys required)
```bash
# YouTube Shorts demo (catches dead subs, botted views, overpriced CPM, wrong GEO)
python main.py --demo --platform youtube_shorts --niche gaming --geo RU,KZ,UA --target 4

# Telegram Channels demo (catches dead ERR channels and artificially boosted views)
python main.py --demo --platform telegram --niche "ai gaming" --geo RU,KZ --target 3 --max-cpm 15
```

### 3. CLI: Live Zero-API-Key Web Mode (+ optional LLM)
```bash
# Live public YouTube (real subscribers, @handles, bio TG/email contacts, RSS views)
python main.py --live --platform youtube_shorts --niche "cs2 shorts" --geo RU,KZ --target 3 --max-subs 500000 --min-views 1000 --max-cpm 15

# Live public Telegram channels (t.me/s/ parsing + graph discovery from seed channels)
python main.py --live --platform telegram --niche "ai" --geo RU,KZ --seeds "neurodromo,aivacancychannel,ai_newz" --target 3 --max-subs 300000 --min-views 1000 --max-cpm 15
```

Optional OpenAI-compatible LLM (Groq, OpenRouter, Gemini, OpenAI, or local Ollama) and Telegram Bot push:
```bash
export LLM_API_KEY="your_key"
export LLM_BASE_URL="https://api.groq.com/openai/v1"
export LLM_MODELS="llama-3.3-70b-versatile,llama-3.1-8b-instant"
export TELEGRAM_BOT_TOKEN="your_bot_token"
export TELEGRAM_CHAT_ID="your_chat_id"
```

### 4. Run Unit Tests & Agent Evals
```bash
python -m unittest discover -s tests -v
python evals/run_evals.py
```
Eval scorecard is written to [evals/eval_report.md](evals/eval_report.md) and can also be run directly from the dashboard:

![Creator Scout Agent Eval Scorecard](docs/evals.png)

## Project Structure
- `web.py` + `static/index.html`: zero-dependency local web dashboard (`localhost:8000`) with REST API and human-in-the-loop SQLite controls.
- `main.py`: CLI runner for YouTube & Telegram demo/live modes.
- `agent/orchestrator.py`: autonomous multi-iteration planning, self-check, and query-expansion retry loop.
- `agent/memory.py`: SQLite persistence for creators, extracted contacts, blocklists, campaign runs, and human decisions.
- `agent/llm_client.py`: OpenAI-compatible client with model fallback chain + hard anti-fraud guardrails + offline heuristic mode.
- `agent/tools/youtube_tool.py`: public YouTube search + channel profile parser (real subs, `@handle`, bio TG/email contacts) + RSS video stats.
- `agent/tools/telegram_tool.py`: public `t.me/s/` channel parser (subs, median post views, ERR, ad contacts, linked-channel graph crawl).
- `agent/tools/fraud_cpm_tool.py`: platform-aware anti-fraud heuristics, median views, stability score, and CPM pricing math.
- `agent/tools/export_tool.py`: Google Sheets CSV exporter + Telegram digest formatter & Bot API sender.
- `evals/run_evals.py`: 5 automated benchmark scenarios (Gaming Shorts, EN Crypto KOLs, Memory Reuse, Retry Expansion, Telegram Channels).
- `tests/test_agent.py`: unit, HTML parser, CLI, and live HTTP dashboard test suite.
