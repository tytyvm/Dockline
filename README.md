# Missed-Call AI Text-Back

When a business misses a call, this system instantly texts the caller back, transcribes
their voicemail, and holds an AI-powered SMS conversation that answers questions from a
business knowledge doc and drives the caller to a booking link. The owner gets notified
of everything and can take over any thread by text.

Built with: **FastAPI** (Python web server) + **Twilio** (phone/SMS) + **Claude API** (the brain).

---

## How a call flows through the system

```
Customer calls business → no answer → carrier forwards to your Twilio number
        │
        ▼
Twilio hits POST /voice on this server
        │
        ├── Caller hears greeting + can leave voicemail (recording disclosed)
        ├── Callers who press 1 get an instant text (once TEXTING_LIVE is on)
        └── Owner gets a "missed call" email
        │
        ▼ (if voicemail left)
Twilio transcribes it → POST /voice/transcription
        └── Owner gets it by email; callers who agreed to texts get an AI follow-up
        │
        ▼
Customer replies by SMS → POST /sms → Claude answers from the knowledge doc
        └── Books via the Calendly link, or escalates to the owner
```

---

## File map

| File | What it does |
|---|---|
| `app/main.py` | The web server — all Twilio webhooks and owner commands |
| `app/ai.py` | Calls the Claude API to generate replies |
| `app/prompts.py` | The AI's instructions (tone, rules, guardrails) |
| `app/sms.py` | Sends texts and owner notifications via Twilio |
| `app/database.py` | SQLite storage for conversations and messages |
| `app/config.py` | Loads settings from your `.env` file |
| `app/knowledge/reel_time_charters.md` | The business knowledge doc — **this is your onboarding template** |
| `.env.example` | Copy to `.env` and fill in your keys |

---

## Setup — Part 1: Accounts and keys (~30 min)

### 1. Anthropic API key
1. Go to https://console.anthropic.com → API Keys → Create Key.
2. Add some credit ($5 goes a very long way for SMS conversations).

### 2. Twilio account + phone number
1. Sign up at https://www.twilio.com (trial works for testing, but trial accounts can
   only text **verified** numbers — verify your own cell to test).
2. Buy a local phone number (Phone Numbers → Buy a Number → pick a 561 number).
   ~$1.15/month.
3. From the Console dashboard, copy your **Account SID** and **Auth Token**.

### 3. A2P 10DLC registration (do this before going live with a real client)
US carriers require business SMS senders to register, or they silently filter your
texts as spam. In the Twilio Console: **Messaging → Regulatory Compliance → A2P 10DLC**.
Register the client's business (you'll need their EIN). Takes a few days to approve.
You can build and test before this is done, but **do not launch a paying client without it.**

### 4. Fill in your .env
```bash
cp .env.example .env
# then edit .env with your real keys
```

---

## Setup — Part 2: Run it locally (~15 min)

```bash
# from the project folder
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Visit http://localhost:8000 — you should see `{"status": "ok", ...}` and any config
problems listed.

**Expose it to Twilio with ngrok** (Twilio needs a public URL to send webhooks to):
```bash
# install from https://ngrok.com (free)
ngrok http 8000
```
Copy the `https://xxxx.ngrok-free.app` URL it gives you and:
1. Set it as `PUBLIC_BASE_URL` in your `.env` (restart the server after).
2. In Twilio Console → your phone number → configure:
   - **A call comes in** → Webhook → `https://xxxx.ngrok-free.app/voice` (HTTP POST)
   - **A message comes in** → Webhook → `https://xxxx.ngrok-free.app/sms` (HTTP POST)

**Test it:** call your Twilio number from your cell. You should hear the greeting,
get a text back within seconds, and (if you set OWNER_PHONE_NUMBER to your own cell)
get the owner notification too. Then text back a question like "how much is a half day?"

> Note: PUBLIC_BASE_URL must exactly match the URL Twilio calls — webhook signature
> verification depends on it. If you get 403s, this mismatch is almost always why.

---

## Setup — Part 3: Deploy for real (~20 min)

[Railway](https://railway.app) is the simplest path:

1. Push this folder to a GitHub repo (keep `.env` out of it — add a `.gitignore` with
   `.env` and `data/` in it).
2. In Railway: New Project → Deploy from GitHub repo.
3. Add all your `.env` values as **Variables** in the Railway dashboard.
4. Set the start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
5. Railway gives you a permanent URL like `https://your-app.up.railway.app` —
   set that as `PUBLIC_BASE_URL` in Railway's variables, and update both webhook
   URLs in the Twilio Console to point at it.

> SQLite note: Railway's filesystem resets on redeploy. Attach a Railway **Volume**
> mounted at `/data` and set `DATABASE_PATH=/data/app.db` so conversations survive
> deploys. (Phase 3 move: switch to Postgres.)

---

## Setup — Part 4: Connect the client's real phone (~5 min)

Simplest: publish the Twilio number and leave `RING_OWNER_FIRST=true`, so it rings the
owner's cell first. If the client wants to keep their own number, set it to `false` and
use forwarding:

The client keeps their number. They set **conditional call forwarding** so only
unanswered/busy calls forward to your Twilio number:

- **Verizon:** dial `*71` + your Twilio number (e.g. `*715615550123`), press call.
  Disable with `*73`.
- **AT&T:** dial `*61*` + number + `#` (no answer) and `*67*` + number + `#` (busy).
  Disable with `#61#` / `#67#`.
- **T-Mobile:** dial `**61*` + number + `#` (no answer). Disable with `##61#`.

(Codes occasionally vary by plan — have the client confirm with their carrier if a
code doesn't take.)

That's the whole client onboarding: fill out a knowledge doc, dial one code, live.

---

## Owner commands (texted to the business's Twilio number)

| Command | Effect |
|---|---|
| `REPLY +15551234567 your message` | Texts the customer as the business; pauses the AI on that thread |
| `PAUSE +15551234567` | AI stops replying to that customer |
| `RESUME +15551234567` | AI resumes |
| `HELP` | Lists commands |

---

## Owner dashboard

`/dashboard` (login: `DASHBOARD_USER` / `DASHBOARD_PASS`) works on a phone or computer.

- **Needs you** lists missed calls, voicemails, website forms, failed replies and anything the
  assistant handed over. Replying, or **Mark as done**, clears it.
- **Replying** sends by the customer's own channel and pauses the assistant on that
  conversation until you hand it back. Texts need `TEXTING_LIVE` and the customer's consent.
- **Website chat** replies need the current `dockline-widget.js` on the client's website.
- **Knowledge** edits the document the assistant answers from, with version history and a test box.
  Once saved there, that version is used instead of `KNOWLEDGE_FILE`.
- **Workflow** sets who answers each channel (assistant, draft for approval, or owner), working
  hours, keyword rules, tone, phone greeting and alerts. It overrides `RING_OWNER_FIRST` and
  `OWNER_ALERT_EMAIL`. The text offer is locked because it must match CAMPAIGN.md.
- Conversations, the edited document and workflow only last if the database is on a disk. See
  Persistence in DEPLOY.md.

---

## Onboarding a new client

1. Copy `app/knowledge/reel_time_charters.md` and fill it in for the new business —
   the section structure (pricing, policies, FAQs, **escalation list**) is the template.
2. Point `KNOWLEDGE_FILE` and `BUSINESS_NAME` at the new doc.
3. For Phase 1, run one deployment per client (Railway makes this cheap). Multi-client
   in one deployment is the Phase 3 refactor.

## Compliance checklist (Florida)

- ✅ Recording disclosure is in the voicemail greeting (FL is two-party consent).
- ✅ First text includes "Reply STOP to opt out"; STOP/START are honored in code and
  by Twilio's carrier-level handling.
- ⬜ A2P 10DLC registration completed before launching a paying client.
- ⬜ For real estate clients later: add fair-housing guardrails to `prompts.py`.

## Costs per client (rough)

- Twilio number: ~$1.15/mo · SMS: ~$0.0083/segment · voicemail transcription: $0.05/min
- Claude API: fractions of a cent per reply
- A busy charter client costs you **$10–30/month** — against a $250–400/month price.

## What's next (Phase 2)

- Google Calendar API booking in-thread (replace the Calendly link)
- Better voicemail transcription (Deepgram/Whisper — Twilio's built-in is mediocre)
- Daily summary text to the owner
- Multi-client support + onboarding form + dashboard (Phase 3)
