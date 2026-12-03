# Email channel setup

The code is done. Email has two directions:

- **Outbound** (replies) — SMTP, already wired. Just set the `SMTP_*` env vars.
- **Inbound** (customer emails reaching the AI) — a provider receives mail at your
  address and POSTs it to `POST /email` on your backend.

## 1. Outbound (set these env vars in Render)
Any SMTP provider works. Example with SendGrid:
```
SMTP_HOST=smtp.sendgrid.net
SMTP_PORT=587
SMTP_USER=apikey
SMTP_PASS=<your SendGrid API key>
EMAIL_FROM=MM Freediving <hello@mmfreediving.com>
```
Gmail works too (`smtp.gmail.com`, port 587, an app password as SMTP_PASS), but a
real provider deliverability-wise is better for a business.

Leave these blank and email simply stays off — the app still runs fine.

## 2. Inbound (so customers can email the AI)
Pick one provider and point it at `https://mmfreediving-backend.onrender.com/email`:

- **SendGrid Inbound Parse:** Settings → Inbound Parse → add host `reply.mmfreediving.com`,
  destination URL = your `/email`. Add the MX record SendGrid gives you.
- **Mailgun:** Receiving → Routes → forward matching mail to the `/email` URL.
- **Postmark:** Inbound stream → set the webhook to the `/email` URL.

The `/email` route already parses SendGrid, Mailgun, and Postmark field names, so
whichever you pick, it just works.

## 3. DNS (so replies don't hit spam)
Add the **SPF**, **DKIM**, and (optionally) **DMARC** records your provider gives you
to the mmfreediving.com DNS (Squarespace). Propagation can take a few hours.

## Test
```bash
# simulate an inbound email hitting your backend:
curl -X POST https://mmfreediving-backend.onrender.com/email \
  -d "from=Jane <jane@gmail.com>" \
  -d "subject=Question" \
  -d "text=how much is the level 1 course?"
# -> {"status":"ok"}  and Jane gets an emailed reply (if SMTP is set)
```
