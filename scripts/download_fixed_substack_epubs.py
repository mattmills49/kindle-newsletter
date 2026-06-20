from __future__ import annotations

import email
import imaplib
import os
from pathlib import Path

from kindle_newsletters.cli import (
    DEFAULT_LABEL,
    GMAIL_IMAP_HOST,
    build_epub,
    load_dotenv,
    parse_newsletter,
)

TARGET_SUBJECTS = {
    "Converting Coal Plants to Natural Gas",
    "The secret cause of the industrial revolution",
}


def main() -> int:
    load_dotenv(Path(".env"))
    out_dir = Path(os.getenv("OUT_DIR", "out"))
    out_dir.mkdir(parents=True, exist_ok=True)
    label = os.getenv("GMAIL_LABEL", DEFAULT_LABEL)

    client = imaplib.IMAP4_SSL(GMAIL_IMAP_HOST)
    try:
        client.login(os.environ["GMAIL_ADDRESS"], os.environ["GMAIL_APP_PASSWORD"])
        status, _ = client.select(f'"{label}"', readonly=True)
        if status != "OK":
            raise RuntimeError(f'Could not select Gmail label "{label}".')

        matches = {}
        for subject in TARGET_SUBJECTS:
            status, data = client.search(None, "SUBJECT", f'"{subject}"')
            if status != "OK":
                raise RuntimeError(f"Gmail search failed for {subject!r}.")
            if data[0]:
                matches[subject] = data[0].split()[-1]

        missing = TARGET_SUBJECTS - matches.keys()
        if missing:
            raise RuntimeError(f"Could not find: {', '.join(sorted(missing))}")

        for subject in sorted(TARGET_SUBJECTS):
            status, message_data = client.fetch(matches[subject], "(BODY.PEEK[])")
            if status != "OK":
                raise RuntimeError(f"Could not fetch {subject!r}.")
            raw_message = next(
                item[1]
                for item in message_data
                if isinstance(item, tuple) and item[1]
            )
            newsletter = parse_newsletter(email.message_from_bytes(raw_message))
            epub_path = build_epub(newsletter, out_dir, include_remote_images=True)
            print(f"Built {epub_path}")
    finally:
        try:
            client.logout()
        except Exception:
            pass

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
