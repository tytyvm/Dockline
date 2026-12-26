# Email setup — Gmail (MM Freediving)

Email has two halves. Outbound is instant; inbound uses an IMAP poller because
Gmail has no inbound webhook.

## 1. Outbound replies (do this now)
You already have `SMTP_USER` + `SMTP_PASS` (a Gmail app password). Add in Render:
```
SMTP_HOST  = smtp.gmail.com
EMAIL_FROM = MM Freediving <mmfreediving@gmail.com>
```
Gmail requires `EMAIL_FROM` to be the authenticated Gmail address, so keep it as
`mmfreediving@gmail.com` (not hello@mmfreediving.com). Port 587 is the default.

Save → redeploy → `/` health shows `email: on`.

Test the full send path (use YOUR personal email as the from):
```
curl -X POST https://mmfreediving-backend.onrender.com/email \
  -d "from=you@example.com" -d "subject=test" -d "text=how much is level 1?"
```
You should get an AI reply in that inbox within a minute.

## 2. Inbound (the IMAP poller)
The poller logs into the Gmail inbox, reads UNSEEN mail, runs each through the
AI, replies, and marks it seen. No DNS, no second provider — it reuses the same
Gmail login. It's on automatically once email is configured.

`/` health will show `email_inbound_poll: on`.

Relevant env vars (all optional — defaults are set for Gmail):
```
IMAP_HOST            = imap.gmail.com   (default)
IMAP_PORT            = 993              (default)
EMAIL_POLL_ENABLED   = true             (default; set false to turn the poller off)
EMAIL_POLL_INTERVAL  = 120             (seconds between polls; default 2 min)
```

### Manual check (test on demand)
Trigger one poll yourself, protected by your dashboard login:
```
curl -u jarvis:YOUR_DASH_PASS -X POST https://mmfreediving-backend.onrender.com/email/poll
```
Returns e.g. `{"configured":true,"processed":1,"skipped":0}`. Send yourself a
test email to mmfreediving@gmail.com, run this, and watch for the reply.

### Keep-alive (so the poller runs 24/7 on the free tier)
Render's free tier sleeps after ~15 min idle, which pauses the poller. A free
uptime pinger keeps it awake:
1. Sign up at **uptimerobot.com** (free) or **cron-job.org** (free).
2. Add an **HTTP(s) monitor** for `https://mmfreediving-backend.onrender.com/`
   with a **5-minute** interval. That's it — it keeps the service awake, and the
   internal loop polls every 2 min.
   - Optional: instead point the monitor at `POST /email/poll` (with HTTP Basic
     auth = your dashboard user/pass) so each ping also forces a poll.

Note: even if the service does sleep, no mail is lost — unseen emails are picked
up on the next poll after it wakes. Keep-alive just makes replies prompt.

When you move to the $7 Starter tier, it's always-on by design and you can drop
the pinger.

## Loop safety
The poller skips mail from your own address and from no-reply / auto-responder
senders, and only ever reads the inbox (its own replies go out via SMTP, not
back into the inbox), so it won't talk to itself.
