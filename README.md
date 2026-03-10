# Kengash uchun Bot 🗳

A Telegram bot for conducting secret-ballot voting sessions for PhD dissertation defence committees.

## Roles

| Role | Description |
|------|-------------|
| **Dev** | Superadmin — can add/remove admins |
| **Kotib (Admin)** | Secretary — manages sessions, jury roster, and archive; also votes |
| **Rais (Chairman)** | Committee chair — votes and receives aggregate session reports |
| **Hakam (Jury)** | Committee member — votes and receives a personal vote confirmation |

## Features

- 🗳 Secret-ballot voting with a configurable timer (5–30 min)
- 👥 Per-session absentee exclusions (excluded members don't receive a ballot or notifications)
- 📋 Full session archive with per-candidate history (admin only)
- 📊 Role-based finalization reports (admin: full breakdown; chairman: aggregate; jury: personal)
- 🔗 One-time invite links for onboarding jury members and admins
- 🔒 Persistent FSM state (survives bot restarts)

## Setup

### 1. Clone and install dependencies

```bash
git clone https://github.com/your-username/kengash_uchun_bot.git
cd kengash_uchun_bot
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env and fill in BOT_TOKEN and DEVELOPER_ID
```

- **BOT_TOKEN** — get from [@BotFather](https://t.me/BotFather)
- **DEVELOPER_ID** — your Telegram numeric user ID (get from [@userinfobot](https://t.me/userinfobot))

### 3. Run

```bash
python main.py
```

The bot will create `voting_bot.db` (main data) and `fsm_state.db` (FSM state) automatically on first run.

## Project structure

```
├── main.py              # Entry point, dispatcher setup
├── constants.py         # Role definitions, shared constants
├── database.py          # All DB access functions
├── utils.py             # Keyboards, finalization logic, shared helpers
├── fsm_storage.py       # SQLite-backed FSM storage
├── handlers/
│   ├── common.py        # Registration, /start, /help, cancel
│   ├── admin.py         # Admin (Kotib) handlers
│   ├── jury.py          # Jury and Chairman handlers
│   └── dev.py           # Developer handlers
├── requirements.txt
├── .env.example         # Environment variable template
└── .gitignore
```

## Environment variables

See [`.env.example`](.env.example) for all available options.
