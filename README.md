# Акылдуу Акча — cloud poster

Runs the **Акылдуу Акча** (Smart Money) auto-poster on a GitHub Actions schedule, so posts go out
even when the owner's laptop is off. Content is POSTed to a Make.com webhook, which fans it out to the
Facebook Page and Instagram (and Threads once configured).

## Schedule (KGT = UTC+6)
| KGT | Mode | Goes to |
|-----|------|---------|
| 09:00 | news | Facebook only |
| 12:00 | story | Facebook + Instagram |
| 15:00 | quote | Facebook + Instagram |
| 18:00 | lesson | Facebook + Instagram |
| 21:00 | news | Facebook only |

`news` posts a finance digest (OpenAI + Tavily + live Binance price) to Facebook; a filter in Make keeps
news off Instagram. `quote`/`lesson`/`story` render a branded square card (Pillow → catbox.moe) that
Instagram uses. Quotes/lessons/curated-stories rotate via `.used.json` (committed back by the workflow so
rotation survives across ephemeral runs).

## Secrets (Settings → Secrets and variables → Actions)
- `MAKE_WEBHOOK_URL` — the Make.com custom-webhook URL (required)
- `OPENAI_API_KEY`, `TAVILY_API_KEY` — for `news` mode (required for news)
- `THREADS_TOKEN`, `THREADS_USER_ID` — optional; set once Threads is enabled

## Manual run / test
Actions → **Akylduu Ackha poster** → **Run workflow** → pick a mode.

## Notes
- GitHub cron can be delayed a few–15 min under load; fine for social posts.
- Scheduled workflows auto-pause after 60 days of no repo activity; the per-run rotation-state commit
  keeps the repo active, so this shouldn't trigger.
- Source of truth for the poster. (A local copy under the owner's `fb-akylduu/` is kept for reference /
  the stories agent, but the laptop's scheduled tasks are disabled to avoid double-posting.)
