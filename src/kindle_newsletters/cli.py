from __future__ import annotations

import argparse
import base64
import contextlib
import dataclasses
import email
import imaplib
import mimetypes
import os
import re
import shlex
import smtplib
import sys
import uuid
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import EmailMessage, Message
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from ebooklib import epub

GMAIL_IMAP_HOST = "imap.gmail.com"
GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 587
DEFAULT_LABEL = "Blogs/Kindle"
DEFAULT_LOOKBACK_DAYS = 3
MAX_IMAGE_BYTES = 5 * 1024 * 1024


@dataclasses.dataclass(frozen=True)
class Newsletter:
    message_id: str
    subject: str
    source: str
    sent_at: datetime
    html: str
    images_by_cid: dict[str, tuple[bytes, str]]

    @property
    def kindle_title(self) -> str:
        return f"{self.subject} - {self.source} - {self.sent_at.strftime('%A')}"


@dataclasses.dataclass(frozen=True)
class Config:
    gmail_address: str
    gmail_app_password: str
    kindle_email: str
    label: str = DEFAULT_LABEL
    out_dir: Path = Path("out")
    since: datetime | None = None
    lookback_days: int = DEFAULT_LOOKBACK_DAYS
    dry_run: bool = False
    include_remote_images: bool = True
    max_newsletters: int | None = None


def main(argv: list[str] | None = None) -> int:
    load_dotenv(Path(".env"))
    args = parse_args(argv)
    config = Config(
        gmail_address=require_env("GMAIL_ADDRESS"),
        gmail_app_password=require_env("GMAIL_APP_PASSWORD"),
        kindle_email=require_env("KINDLE_EMAIL"),
        label=os.getenv("GMAIL_LABEL", DEFAULT_LABEL),
        out_dir=Path(os.getenv("OUT_DIR", "out")),
        since=parse_since(os.getenv("SINCE_ISO")),
        lookback_days=int(os.getenv("LOOKBACK_DAYS", str(DEFAULT_LOOKBACK_DAYS))),
        dry_run=args.dry_run or env_bool("DRY_RUN"),
        include_remote_images=not env_bool("DROP_REMOTE_IMAGES"),
        max_newsletters=int(os.getenv("MAX_NEWSLETTERS_PER_RUN", "0")) or None,
    )

    config.out_dir.mkdir(parents=True, exist_ok=True)

    newsletters = fetch_labeled_newsletters(config)
    if config.max_newsletters is not None:
        newsletters = newsletters[: config.max_newsletters]

    if not newsletters:
        print("No newsletters found in the selected time window.")
        return 0

    for newsletter in newsletters:
        epub_path = build_epub(newsletter, config.out_dir, config.include_remote_images)
        if config.dry_run:
            print(f"Built {epub_path}; dry run enabled, not emailing.")
        else:
            send_to_kindle(config, newsletter.kindle_title, epub_path)
            print(f"Sent {epub_path.name} to {config.kindle_email}.")

    return 0


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build EPUBs without sending email.",
    )
    return parser.parse_args(argv)


def require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value


def env_bool(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        parsed = shlex.split(value, comments=False, posix=True)
        os.environ[key] = parsed[0] if parsed else ""


def parse_since(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise SystemExit(f"Invalid SINCE_ISO value: {value}") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def fetch_labeled_newsletters(config: Config) -> list[Newsletter]:
    since = config.since or datetime.now(timezone.utc) - timedelta(
        days=config.lookback_days
    )
    print(f"Scanning Gmail label {config.label!r} since {since.isoformat()}.")

    client = imaplib.IMAP4_SSL(GMAIL_IMAP_HOST)
    try:
        client.login(config.gmail_address, config.gmail_app_password)
        status, _ = client.select(f'"{config.label}"', readonly=True)
        if status != "OK":
            available = matching_mailboxes(client, config.label)
            hint = f" Similar labels: {', '.join(available)}." if available else ""
            raise RuntimeError(f'Could not select Gmail label "{config.label}".{hint}')

        criteria = f'(SINCE "{since.strftime("%d-%b-%Y")}")'
        status, data = client.search(None, criteria)
        if status != "OK":
            raise RuntimeError(f"IMAP search failed with status {status}.")

        newsletters: list[Newsletter] = []
        for imap_id in data[0].split():
            status, msg_data = client.fetch(imap_id, "(BODY.PEEK[])")
            if status != "OK":
                print(f"Skipping IMAP id {imap_id!r}; fetch failed.", file=sys.stderr)
                continue
            raw_message = next(
                item[1] for item in msg_data if isinstance(item, tuple) and item[1]
            )
            parsed = email.message_from_bytes(raw_message)
            newsletter = parse_newsletter(parsed)
            if newsletter.sent_at.astimezone(timezone.utc) <= since:
                continue
            newsletters.append(newsletter)
        client.logout()
    except Exception:
        with contextlib.suppress(Exception):
            client.logout()
        raise
    newsletters.sort(key=lambda item: item.sent_at)
    return newsletters


def matching_mailboxes(client: imaplib.IMAP4_SSL, label: str) -> list[str]:
    status, data = client.list()
    if status != "OK":
        return []
    needle = label.split("/")[-1].lower()
    matches: list[str] = []
    for raw_mailbox in data:
        if not raw_mailbox:
            continue
        decoded = raw_mailbox.decode("utf-8", errors="replace")
        if needle in decoded.lower():
            matches.append(decoded)
    return matches[:5]


def parse_newsletter(message: Message) -> Newsletter:
    subject = decode_mime_header(message.get("Subject")) or "Newsletter"
    message_id = stable_message_id(message)
    sent_at = parse_message_date(message.get("Date"))
    source = source_from_sender(message.get("From"))
    html = preferred_body(message)
    images_by_cid = collect_inline_images(message)
    return Newsletter(
        message_id=message_id,
        subject=clean_title(subject),
        source=clean_title(source),
        sent_at=sent_at,
        html=html,
        images_by_cid=images_by_cid,
    )


def stable_message_id(message: Message) -> str:
    header_id = message.get("Message-ID") or message.get("Message-Id")
    if header_id:
        return header_id.strip()
    fallback = "\n".join(
        [
            message.get("Date", ""),
            message.get("From", ""),
            message.get("Subject", ""),
        ]
    )
    return base64.urlsafe_b64encode(fallback.encode("utf-8")).decode("ascii")


def decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    return str(make_header(decode_header(value))).strip()


def parse_message_date(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def source_from_sender(value: str | None) -> str:
    addresses = getaddresses([decode_mime_header(value)])
    if not addresses:
        return "Unknown"
    display_name, address = addresses[0]
    if display_name:
        return display_name
    domain = address.split("@")[-1] if "@" in address else address
    return domain or "Unknown"


def preferred_body(message: Message) -> str:
    html = first_part(message, "text/html")
    if html:
        return html
    text = first_part(message, "text/plain") or ""
    escaped = (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br />\n")
    )
    return f"<html><body><p>{escaped}</p></body></html>"


def first_part(message: Message, content_type: str) -> str | None:
    if message.get_content_type() == content_type and not message.is_multipart():
        payload = message.get_payload(decode=True)
        return decode_payload(payload, message.get_content_charset())

    for part in message.walk():
        if part.get_content_type() != content_type:
            continue
        disposition = (part.get("Content-Disposition") or "").lower()
        if "attachment" in disposition:
            continue
        payload = part.get_payload(decode=True)
        return decode_payload(payload, part.get_content_charset())
    return None


def decode_payload(payload: bytes | None, charset: str | None) -> str:
    if payload is None:
        return ""
    for candidate in [charset, "utf-8", "windows-1252", "latin-1"]:
        if not candidate:
            continue
        try:
            return payload.decode(candidate)
        except UnicodeDecodeError:
            continue
    return payload.decode("utf-8", errors="replace")


def collect_inline_images(message: Message) -> dict[str, tuple[bytes, str]]:
    images: dict[str, tuple[bytes, str]] = {}
    for part in message.walk():
        if not part.get_content_type().startswith("image/"):
            continue
        content_id = part.get("Content-ID")
        if not content_id:
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        images[content_id.strip("<>")] = (payload, part.get_content_type())
    return images


def build_epub(
    newsletter: Newsletter, out_dir: Path, include_remote_images: bool = True
) -> Path:
    book = epub.EpubBook()
    book.set_identifier(newsletter.message_id)
    book.set_title(newsletter.kindle_title)
    book.set_language("en")
    book.add_author(newsletter.source)

    soup = prepare_html(newsletter.html)
    image_items = embed_images(
        book, soup, newsletter.images_by_cid, include_remote_images=include_remote_images
    )
    chapter = epub.EpubHtml(title=newsletter.kindle_title, file_name="chapter.xhtml")
    chapter.set_content(render_chapter(newsletter, soup))
    book.add_item(chapter)

    ncx = epub.EpubNcx()
    book.add_item(ncx)
    css = epub.EpubItem(
        uid="style",
        file_name="style/newsletter.css",
        media_type="text/css",
        content=DEFAULT_CSS,
    )
    book.add_item(css)
    chapter.add_item(css)

    book.toc = [chapter]
    book.spine = [chapter]

    out_path = out_dir / f"{sanitize_filename(newsletter.kindle_title)}.epub"
    epub.write_epub(str(out_path), book, {})
    return out_path


def prepare_html(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "lxml")
    body = substack_article_body(soup) or soup.body or soup
    for tag in body(["script", "style", "form", "iframe", "object", "embed", "input"]):
        tag.decompose()
    normalize_blockquotes(body)
    for anchor in body.find_all("a"):
        anchor.unwrap()
    for tag in body.find_all(True):
        allowed_attrs = {}
        if tag.name == "img" and tag.get("src"):
            allowed_attrs["src"] = tag["src"]
            if tag.get("alt"):
                allowed_attrs["alt"] = tag["alt"]
        tag.attrs = allowed_attrs
    return BeautifulSoup(str(body), "lxml")


def substack_article_body(soup: BeautifulSoup):
    article = soup.select_one(".body.markup")
    if article is None:
        return None

    for widget in article.select(
        ".subscribe-widget, .subscription-widget, .post-ufi, .button-wrapper"
    ):
        widget.decompose()

    for table in article.find_all("table"):
        if table.get_text(strip=True):
            continue
        images = table.find_all("img")
        if len(images) == 1:
            table.replace_with(images[0])

    return article


def normalize_blockquotes(body: BeautifulSoup) -> None:
    for tag in body.find_all(True):
        if tag.name == "blockquote":
            continue
        if tag.name not in {"div", "p", "section", "article"}:
            continue
        if has_blockquote_signal(tag):
            tag.name = "blockquote"


def has_blockquote_signal(tag) -> bool:
    class_names = " ".join(tag.get("class", []))
    marker = " ".join(
        [
            class_names,
            tag.get("id", ""),
            tag.get("name", ""),
            tag.get("type", ""),
        ]
    ).lower()
    quote_marker_pattern = (
        r"(^|[-_\s])(blockquote|pullquote|quote|quoted|citation|cite)([-_\s]|$)"
    )
    if re.search(quote_marker_pattern, marker):
        return True

    style = tag.get("style", "").lower()
    if "border-left" in style:
        return True
    return "mso-border-left-alt" in style


def embed_images(
    book: epub.EpubBook,
    soup: BeautifulSoup,
    images_by_cid: dict[str, tuple[bytes, str]],
    include_remote_images: bool,
) -> list[epub.EpubItem]:
    image_items: list[epub.EpubItem] = []
    for index, img in enumerate(soup.find_all("img"), start=1):
        src = img.get("src", "")
        image_bytes: bytes | None = None
        media_type = "image/jpeg"

        if src.startswith("cid:"):
            cid = src[4:].strip("<>")
            if cid in images_by_cid:
                image_bytes, media_type = images_by_cid[cid]
        elif src.startswith("data:image/"):
            image_bytes, media_type = decode_data_uri(src)
        elif src.startswith(("http://", "https://")) and include_remote_images:
            image_bytes, media_type = download_image(src)

        if not image_bytes:
            img.decompose()
            continue

        extension = mimetypes.guess_extension(media_type) or ".jpg"
        file_name = f"images/image-{index}{extension}"
        item = epub.EpubImage(
            uid=f"image-{index}",
            file_name=file_name,
            media_type=media_type,
            content=image_bytes,
        )
        book.add_item(item)
        image_items.append(item)
        img["src"] = file_name
    return image_items


def decode_data_uri(src: str) -> tuple[bytes | None, str]:
    header, _, payload = src.partition(",")
    media_type = header.removeprefix("data:").split(";")[0] or "image/jpeg"
    if ";base64" not in header:
        return None, media_type
    try:
        image_bytes = base64.b64decode(payload, validate=True)
    except ValueError:
        return None, media_type
    if len(image_bytes) > MAX_IMAGE_BYTES:
        return None, media_type
    return image_bytes, media_type


def download_image(src: str) -> tuple[bytes | None, str]:
    parsed = urlparse(src)
    if parsed.scheme not in {"http", "https"}:
        return None, "image/jpeg"
    try:
        response = requests.get(src, timeout=10)
        response.raise_for_status()
    except requests.RequestException:
        return None, "image/jpeg"
    content_type = response.headers.get("Content-Type", "image/jpeg").split(";")[0]
    if not content_type.startswith("image/"):
        return None, content_type
    if len(response.content) > MAX_IMAGE_BYTES:
        return None, content_type
    return response.content, content_type


def render_chapter(newsletter: Newsletter, soup: BeautifulSoup) -> str:
    body = soup.body or soup
    content = "".join(str(child) for child in body.children)
    return f"""<html>
  <body>
    <h1>{escape_xml(newsletter.subject)}</h1>
    <p class="source">{escape_xml(newsletter.source)} - {newsletter.sent_at.strftime('%A')}</p>
    {content}
  </body>
</html>
"""


def clean_title(value: str) -> str:
    value = re.sub(r"\s+", " ", value).strip()
    return value or "Newsletter"


def sanitize_filename(value: str) -> str:
    value = clean_title(value)
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", value)
    value = re.sub(r"\s+", " ", value).strip(" .-")
    return value[:150] or f"newsletter-{uuid.uuid4().hex[:8]}"


def escape_xml(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def send_to_kindle(config: Config, subject: str, epub_path: Path) -> None:
    message = EmailMessage()
    message["From"] = config.gmail_address
    message["To"] = config.kindle_email
    message["Subject"] = subject
    message.set_content("Attached for Kindle.")
    message.add_attachment(
        epub_path.read_bytes(),
        maintype="application",
        subtype="epub+zip",
        filename=epub_path.name,
    )

    with smtplib.SMTP(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT) as smtp:
        smtp.starttls()
        smtp.login(config.gmail_address, config.gmail_app_password)
        smtp.send_message(message)


DEFAULT_CSS = b"""
body {
  color: #111;
  font-family: serif;
  line-height: 1.45;
  margin: 0;
  padding: 0;
  width: 100%;
}
h1 {
  font-size: 1.4em;
  line-height: 1.2;
}
.source {
  color: #555;
  font-size: 0.85em;
  margin-bottom: 1.5em;
}
blockquote {
  border-left: 0.2em solid #777;
  box-sizing: border-box;
  color: #333;
  margin: 1em 0;
  max-width: 100%;
  padding: 0.1em 0 0.1em 0.8em;
  word-wrap: break-word;
}
table {
  border-collapse: collapse;
  table-layout: fixed;
  width: 100%;
}
td,
th,
div,
p,
li {
  max-width: 100%;
  word-wrap: break-word;
}
img {
  box-sizing: border-box;
  display: block;
  height: auto;
  margin: 1em auto;
  max-width: 100%;
}
"""
