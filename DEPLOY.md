# Dockline — Get Live (fastest path)

You already have a lean chat-only backend on Render at
`mmfreediving-backend.onrender.com`. This repo is the FULL app (chat + SMS +
voice + email) in one service. The plan: push this to GitHub, point your
existing Render service at it, set env vars, and wire Twilio. Chat keeps working;
phone turns on once A2P is approved.

---

## 1. Push to GitHub (5 min)
```bash
cd dockline
git init
git add .
git commit -m "Consolidated multi-channel Dockline backend"
gh repo create dockline --private --source=. --push      # or make the repo on github.com and push
```

## 2. Point Render at it (10 min)
In the Render dashboard, open your existing `mmfreediving-backend` service →
Settings → Build & Deploy:
- **Repository:** connect `tytyvm/dockline`
- **Start command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- **Environment variables** (Settings → Environment): set every key from
  `.env.example` with real values:
  - `ANTHROPIC_API_KEY`
  - `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` (your 561 number, +1…)
  - `OWNER_PHONE_NUMBER` (your cell, +1…)
  - `BUSINESS_NAME=MM Freediving`
  - `KNOWLEDGE_FILE=app/knowledge/mm_freediving.md`
  - `PUBLIC_BASE_URL=https://mmfreediving-backend.onrender.com`  ← MUST match the real URL exactly (Twilio signature depends on it)
  - `ALLOWED_ORIGINS=https://mmfreediving.com,https://www.mmfreediving.com`
  - `CLAUDE_MODEL=claude-haiku-4-5` (or a Sonnet string for higher quality)
  - `DATABASE_PATH=/data/app.db`  ← only if you attach a disk (next line)

> **Persistence:** Render's filesystem resets on each deploy, and on the free plan also each
> time the service goes to sleep. That wipes SQLite: conversations, and any
> knowledge or workflow changes saved on the dashboard.
> Add a **Disk** (Settings → Disks, mount path `/data`) and set
> `DATABASE_PATH=/data/app.db` so conversations survive deploys. Disks require a
> paid instance.

> **Speed:** the free tier **spins down when idle** (~50s cold start). That's fine
> for chat but bad for missed-call text-back (the whole pitch is *instant*), and a
> cold start can make Twilio time out. For the live product / demos, use the **$7/mo
> Starter** instance so it's always on.

## 3. Deploy & verify (2 min)
After it deploys, hit the URL in a browser — you should see:
`{"status":"ok","business":"MM Freediving","config_problems":[]}`
If `config_problems` lists anything, a required env var is missing.

Quick chat test (no website needed):
```bash
curl -X POST https://mmfreediving-backend.onrender.com/chat \
  -H "Content-Type: application/json" \
  -d '{"session_id":"test1","message":"how much is level 1?"}'
```
Expect `{"reply":"..."}`.

## 4. Wire the widget (already live — just confirm)
Your site already loads `dockline-widget.js` pointing at the Render URL. Nothing to
change unless the URL moved. (CORS is now locked to mmfreediving.com, so the widget
works and random sites can't call your backend.)

## 5. Turn on PHONE (after A2P shows Verified)
In the Twilio Console, open your 561 number
(https://console.twilio.com/us1/develop/phone-numbers/manage/incoming):
- **A call comes in** → Webhook → `https://mmfreediving-backend.onrender.com/voice` (HTTP POST)
- **A message comes in** → Webhook → `https://mmfreediving-backend.onrender.com/sms` (HTTP POST)

Give customers the 561 number. It rings `OWNER_PHONE_NUMBER` for about 20 seconds and
says "Press any key to answer". If nobody does, Dockline takes the call.

A business that keeps its own number can instead set **conditional call forwarding** on
that line, so only *unanswered* calls reach Dockline (carrier dial codes in README.md).
For those, set `RING_OWNER_FIRST=false`.

Test it from a phone other than `OWNER_PHONE_NUMBER`, because the app skips the
owner's own calls.

> **Calls and voicemail work before A2P is approved.** Until then the greeting doesn't
> promise a text, and you get each missed call and voicemail by email (at
> `OWNER_ALERT_EMAIL`, or `SMTP_USER` if that is blank).
>
> **Once the campaign shows Verified**, set `TEXTING_LIVE=true` in Render. Callers can
> then press 1 to get a text, and you get text alerts too. The campaign wording is in
> `CAMPAIGN.md`, and the matching website pages are in `website/`. If a carrier blocks a text, you get an email with the
> reason.

## 6. EMAIL
See `EMAIL_SETUP.md`. On Render's free plan, sending goes through a small Google script.
