# Rednour lead engine

Runs on GitHub Actions, 24/7, without anyone's computer on.

**Jefferson clerk feed** (`.github/workflows/clerk-feed.yml`): every hour from 6 AM to 11 PM Eastern and every 2 hours overnight, it:
1. Signs in to search.jeffersondeeds.com and pulls yesterday's and today's Building & Housing / city liens, lis pendens and wills / affidavits of descent.
2. Groups the filings by property. It drops the West End (40210/40211/40212, Portland, Russell), institutional owners, commercial properties, properties where the PVA owner changed, and anything already posted in Slack.
3. Ranks each lead:
   - **CALL**: Tier 1 is lis pendens and probate. Tier 2 is boarded houses, multiple liens, owners with several liened properties, and entity owners with unpaid fines. New CALL leads are capped at 25 a day, and Tier 1 is never capped.
   - **MAIL**: the rest go to the nurture list.
4. Posts CALL cards to #code-lien-alert, #lis-pendens-alert and #probate-alert, and posts MAIL digests to #mail-nurture-list. It tags Chandler from 8 AM to 9 PM.

## Secrets (Settings → Secrets and variables → Actions)
- `SLACK_BOT_TOKEN`: the bot token (xoxb-…) for the "Rednour Lead Bot" Slack app. Its scopes are chat:write, channels:history, groups:history and groups:read. Invite the bot to each lead channel.
- `CLERK_USERNAME` and `CLERK_PASSWORD`: the jeffersondeeds.com login.

## Test run
Go to Actions → Jefferson clerk feed → Run workflow. With "dry run" checked, it prints the cards to the log and posts nothing.

If the clerk login fails, the feed posts one alert a day in #lead-follow-ups.
