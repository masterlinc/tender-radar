# TenderRadar Business Opportunity Tracker

> Crawl tender & business opportunities from departments in your target region (Taxation / Education / Healthcare / Transport, etc.) → assign to business units → collaborate on an online board → review in weekly meetings → persist progress into Obsidian.
> An opportunity tracker for individuals and teams: public tender information as the core data source, supporting the "collect → assign → follow up → review" loop.

**Brand identity**: TenderRadar tech blue `#0060B0` + accent orange `#FF9900` (TenderRadar brand visual system).

## ✨ Features

- **Tender crawling**: keyword combinations (e.g. `税务局 培训`, `教育厅 信息化`, space = AND; configurable for any region/department) crawl China Government Procurement Network (ccgp) daily; parses title/date/buyer/link
- **Filter & dedupe**: compound keyword matching + SQLite fingerprint dedupe (no cross-day duplicates)
- **Daily report**: aggregates new opportunities; can auto-push to WeChat group (wcferry, needs Windows real-device integration)
- **Obsidian persistence**: reports & board feedback auto-written to "Operation Management Zone" (detail cards + daily summary + follow-up cards)
- **Online board** (webapp):
  - Task cards: title (clickable ccgp link), budget, deadline, qualification requirements, buyer, winning vendor
  - Status flow: Pending → Evaluating → Registered → Bid → Won / Abandoned
  - Progress feedback: name + content timeline, real-time multi-user collaboration
  - Manual opportunity entry (bid / result reference / market intelligence)
- **Authentication**: nothing visible without login; admin manages users (create/disable/by-dept); members cannot see admin entry
- **Weekly report**: dept × status matrix, KPIs, 7-day deadline alerts, print-friendly; configurable nature / period / fields
- **Public access**: Cloudflare free tunnel (HTTPS, no account / ICP filing required)

## 🏗️ Architecture

```text
┌──────────────────────────────────────────────────────┐
│ Source (China Government Procurement Network - ccgp) │
│   └ keyword combos: Target region + Tax/Education/  │
│      Medical/Transport/Training/Informatization     │
└──────────────┬───────────────────────────────────────┘
               ▼
┌──────────────────────────────────────────────────────┐
│ Scheduler (APScheduler daily 08:30)                   │
│   crawl → filter(combo AND) → dedupe(SQLite) → report │
└──────────────┬───────────────────────────────────────┘
               ▼
┌──────────────────────────────────────────────────────┐
│ WebApp (Flask :8000, login-protected)                 │
│   Board(tasks/status/feedback) ｜ Report(matrix/alert)│
│   ｜ User Management                                  │
└──────┬───────────────────────────────────────┬───────┘
       │                                        │
       ▼                                        ▼
  Obsidian Operation Management Zone    Public entry (Cloudflare Tunnel)
  (detail+summary+follow-up cards)        https://*.trycloudflare.com
```

**Tech stack**: Python 3.11+ · Flask 3 · SQLite · APScheduler · requests · BeautifulSoup · Jinja2 · pytest
(Zero-build frontend, mobile-friendly, adapted for WeChat in-app browser)

## 🚀 Quick Start

```bash
git clone <repo-url>
cd tenderradar-opportunity-tracker
cp config.example.yaml config.yaml     # fill in your Obsidian vault path, etc.
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,webapp]"
python -m pytest -v                    # 41 tests
python -m yundian --now                # run a daily report once (console mode)
```

### Online Board

```bash
cd webapp
../.venv/bin/python app.py             # default admin/admin123 (change after login)
```

- Local: http://127.0.0.1:8000
- LAN: http://<your-ip>:8000 (colleagues on the same WiFi)
- Public: `bash deploy/tencent/tunnel.sh` (Cloudflare free tunnel; random domain changes each restart)

### Daily Automated Run

```bash
python -m yundian                      # per config.yaml schedule.time (default 08:30)
```

## ⚙️ Configuration (config.example.yaml → config.yaml)

| Key | Description |
|---|---|
| `keywords` | Keyword combinations (space = AND), e.g. `税务局 培训`; configurable for any region/department |
| `delivery.type` | `console` (debug) / `wecom_webhook` (WeCom, send-only) / `wcferry` (personal WeChat, send+receive) |
| `obsidian.vault_path` | Obsidian Vault root (for auto-writing follow-up cards) |
| `obsidian.auto_write` | Auto-write daily report into Obsidian |
| `schedule.time` | Daily execution time (HH:MM) |
| `feedback.followup_patterns` | Keywords detecting "worth following up" (excludes "不错" by default to avoid noise) |

## 🧪 Tests

```bash
python -m pytest -v          # 41 passed (crawlers/filter/dedupe/report/auth/feedback/Obsidian)
```

## 📁 Project Structure

```text
├── src/yundian/          # Core library: crawlers, filter, dedupe, report, Obsidian writer, scheduler
│   ├── crawlers/         #   ccgp / cebpub / yngp sources + registry
│   ├── pipeline/         #   keyword filter, SQLite dedupe, report builder
│   ├── deliver/          #   Notifier interface (console/webhook/wcferry)
│   ├── feedback/         #   group feedback intent & follow-up collector
│   ├── storage/          #   SQLite store + Obsidian card writer
│   └── scheduler.py      #   daily scheduling main flow
├── webapp/               # Online board (Flask + static pages + SQLite)
│   ├── app.py            #   auth/tasks/feedback/report APIs + Obsidian sync
│   ├── static/           #   board / report / login / admin pages
│   └── data/             #   tasks.db (runtime, not tracked) + seed data
├── deploy/tencent/       # Tencent Cloud deployment scripts + Cloudflare tunnel script
├── tests/                # 41 tests (local fixtures, no network dependency)
├── docs/                 # implementation plan & deployment docs
└── config.example.yaml   # config template (sanitized)
```

## 🔒 Security Notes

- Passwords hashed (werkzeug); session key overridable via `YUNDIAN_SECRET_KEY` env var
- **Not committed**: `webapp/data/tasks.db` (tasks/accounts/feedback), `config.yaml` (local paths), `.env`
- Personal WeChat hook (wcferry) is unofficial and carries account-ban risk; use a test account

## 🛠️ Deployment

- **Local/LAN**: `cd webapp && ../.venv/bin/python app.py`
- **Public (free)**: `bash deploy/tencent/tunnel.sh` → get a trycloudflare.com public URL (changes on restart)
- **Tencent Cloud (long-term)**: see `deploy/tencent/DEPLOY.md` (one-click Lightweight Server deploy)

## 🗺️ Roadmap

- 🔄 wcferry real-device integration (auto push to group + listen to group messages)
- 🔄 Task owner field, per-dept data isolation
- ⬜ One-click weekly summary, deadline-3-day reminders, period snapshot comparison
- ⬜ More sources (cebpub/yngp), LLM-based feedback intent detection

Full PRD / iteration roadmap: see [docs/PRD.md](docs/PRD.md) and [docs/ROADMAP-NEXT.md](docs/ROADMAP-NEXT.md).

## 📄 License

Open source (Public repository). See the LICENSE file in the repo.
