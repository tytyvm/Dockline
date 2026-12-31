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

> **Persistence:** Render's filesystem resets on each deploy, which wipes SQLite.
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

Then set **conditional call forwarding** on your real line so only *unanswered*
calls forward to the 561 number (carrier dial codes in README.md).

> Voice works even before A2P. Only the outbound *text-back* needs the campaign
> Verified. So you can test the call + voicemail flow now.

## 6. EMAIL
See `EMAIL_SETUP.md`. Sending needs a paid Render plan.

## 7. The Dockline sales site
The pages in `site/` are served by this same app at `/site/`, so they go live with each
deploy and need no extra hosting. The demo there gives real AI replies using your
`ANTHROPIC_API_KEY`, capped at `DEMO_DAILY_LIMIT` replies a day (300 by default), then
falls back to scripted ones. Enquiries from the contact form show on the dashboard and
are emailed to `LEAD_EMAIL` (or `SMTP_USER` if blank). Without a persistent disk a
redeploy clears the dashboard, so get email working before you share the site.

To give a prospect their own demo: open the site, choose **Your business**, type their
name and prices, and click **Copy a link to this demo**.
