# Kindle Newsletters

This project runs nightly in GitHub Actions, scans the Gmail label `Blogs/Kindle`,
converts each matching newsletter into its own EPUB, and emails the EPUB to
your Kindle address.

The EPUB title and attachment name use:

```text
title of the newsletter - source - day of week
```

Example:

```text
Market Notes - Example News - Wednesday.epub
```

## Gmail and Kindle Setup

1. In Gmail, label the newsletters you want to send with `Blogs/Kindle`.
2. In your Google Account, turn on 2-Step Verification if it is not already on.
3. Create a Google app password for this automation.
4. In Amazon's Kindle settings, make sure your Gmail address is listed as an
   approved sender for Send to Kindle.

The app password is created once. The GitHub Action uses that password from a
secret each night; it does not require an interactive 2FA prompt when it runs.

## GitHub Secrets

Add these repository secrets under Settings -> Secrets and variables -> Actions:

```text
GMAIL_ADDRESS
GMAIL_APP_PASSWORD
KINDLE_EMAIL
```

## Time Window

The workflow leaves Gmail untouched: it does not mark messages read and does
not move or relabel them.

Each scheduled run asks the GitHub Actions API for the previous successful run
of this workflow and scans messages newer than that timestamp. If no previous
successful run exists, it falls back to `LOOKBACK_DAYS`, which is set to 3 days
in the workflow.

This keeps the setup lightweight and avoids a state file. The tradeoff is that
if a run sends one or more EPUBs and then fails before GitHub records the run as
successful, those newsletters may be resent on the next run.

## Images and Links

Images are kept when possible:

- Inline `cid:` images are embedded.
- `data:image/...` images are embedded if they are small enough.
- Remote `http` or `https` images are downloaded and embedded when reachable.

Links are intentionally dropped, preserving only their visible text.

To skip remote image downloads, set this environment variable in the workflow:

```text
DROP_REMOTE_IMAGES=true
```

## Local Dry Run

Install and run locally:

```bash
uv sync --extra test
uv run pytest
uv run kindle-newsletters --dry-run
```

For local runs, create a `.env` file:

```text
GMAIL_ADDRESS="you@gmail.com"
GMAIL_APP_PASSWORD="your-app-password"
KINDLE_EMAIL="your-kindle-address@kindle.com"
```

Dry runs build EPUBs in `out/`, but do not email Kindle.
