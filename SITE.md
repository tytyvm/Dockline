# The Dockline sales site
The pages in `site/` are served by this same app at `/site/`, so they go live with each
deploy and need no extra hosting. The demo there gives real AI replies using your
`ANTHROPIC_API_KEY`, capped at `DEMO_DAILY_LIMIT` replies a day (300 by default), then
falls back to scripted ones. Enquiries from the contact form show on the dashboard and
are emailed to `LEAD_EMAIL` (or `SMTP_USER` if blank). Without a persistent disk a
redeploy clears the dashboard, so get email working before you share the site.

To give a prospect their own demo: open the site, choose **Your business**, type their
name and prices, and click **Copy a link to this demo**.
