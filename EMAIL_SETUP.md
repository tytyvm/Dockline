# Email setup — Gmail (MM Freediving)

Every 2 minutes the app checks the Gmail inbox, answers new customer emails with
the AI, and marks each one read once the reply has actually been sent.

## 1. Settings (Render → Environment)
```
SMTP_USER  = mmfreediving@gmail.com
SMTP_PASS  = the 16-letter Gmail app password (spaces are fine)
EMAIL_FROM = MM Freediving <mmfreediving@gmail.com>
```
These let the app read the inbox. `EMAIL_FROM` must be the same Gmail address.

Optional, with their defaults:
```
EMAIL_POLL_ENABLED        = true   (false turns answering off)
EMAIL_POLL_INTERVAL       = 120    (seconds between checks)
EMAIL_MAX_AGE_HOURS       = 24     (older mail is never answered)
EMAIL_MAX_REPLIES_PER_DAY = 10     (per address, stops two bots emailing forever)
IMAP_HOST / IMAP_PORT     = imap.gmail.com / 993
```

## 2. Sending
Render's free plan
[blocks normal email sending](https://render.com/articles/can-i-send-email-over-smtp-from-render),
so pick one:

### Free plan: a small Google script
The script lives in your Google account and sends from your Gmail. Setup is once,
about 5 minutes. Google limits a free Gmail account to about 100 emails a day this way.

1. Signed in as **mmfreediving@gmail.com**, open https://script.google.com and click
   **New project**.
2. Delete what is there, paste all of [`google-script/Code.gs`](google-script/Code.gs)
   and save.
3. Choose `setup` in the function menu at the top and click **Run**. Google asks for
   permission. It warns that the app isn't verified, because it is your own script:
   click **Advanced**, then **Go to (project name)**, then **Allow**.
4. The log at the bottom shows `GMAIL_SCRIPT_SECRET = ...`. Copy the value.
5. Click **Deploy → New deployment**, choose type **Web app**, and set
   **Execute as: Me** and **Who has access: Anyone**. Click **Deploy** and copy the
   Web app URL, which ends in `/exec`. ("Anyone" only means Render can reach it.
   Nothing is sent without the secret.)
6. Add both in Render → Environment:
   ```
   GMAIL_SCRIPT_URL    = the URL ending in /exec
   GMAIL_SCRIPT_SECRET = the value from step 4
   ```

Keep the secret private: anyone who has it can send email as you. After changing the
script later, use **Deploy → Manage deployments → Edit → New version**.

### Paid plan (Starter or higher): normal sending
Set `SMTP_HOST = smtp.gmail.com` and leave the two `GMAIL_SCRIPT_` settings out.

## 3. Check it
1. Open https://mmfreediving-backend.onrender.com/ and look at `email_inbound_poll`.
   `on` means the last check could log in, read the inbox and send. Otherwise it
   says what is wrong.
2. Email mmfreediving@gmail.com from another address and wait about 2 minutes.
   Don't open the email in Gmail first: opened mail counts as handled.

To check right away instead of waiting:
```
curl -u DASHBOARD_USER:DASHBOARD_PASS -X POST https://mmfreediving-backend.onrender.com/email/poll
```

## What you will see in Gmail
| Email looks | Meaning |
|---|---|
| Read | The AI answered it |
| Unread with a star | Needs you: the AI failed, is paused, or hit the daily limit |
| Unread | Left alone (old, newsletter, automated), or waiting to be retried |

Star an unread email yourself to keep the AI from answering it.

## Keep-alive (free plan only)
Render's free tier sleeps after ~15 min idle, which pauses the poller. A free
uptime pinger keeps it awake:
1. Sign up at **uptimerobot.com** (free) or **cron-job.org** (free).
2. Add an **HTTP(s) monitor** for `https://mmfreediving-backend.onrender.com/`
   with a **5-minute** interval. That's it — it keeps the service awake, and the
   internal loop polls every 2 min.
   - Optional: instead point the monitor at `POST /email/poll` (with HTTP Basic
     auth = your dashboard user/pass) so each ping also forces a poll.

Starter is always on, so you can drop the pinger there.

## The `/email` endpoint
Only needed with an inbound-parse provider (SendGrid, Mailgun, Postmark) instead of
Gmail. It needs the dashboard login, because it emails whatever address it is given:
`https://DASHBOARD_USER:DASHBOARD_PASS@mmfreediving-backend.onrender.com/email`
