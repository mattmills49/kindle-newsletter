from __future__ import annotations

import os
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from zipfile import ZipFile

from kindle_newsletters.cli import (
    DEFAULT_LABEL,
    Newsletter,
    build_epub,
    load_dotenv,
    parse_since,
    parse_newsletter,
    prepare_html,
    sanitize_filename,
)


def test_parse_newsletter_prefers_html_and_source_display_name() -> None:
    message = EmailMessage()
    message["Subject"] = "A Good Issue"
    message["From"] = "Daily Example <hello@example.com>"
    message["Date"] = "Tue, 16 Jun 2026 09:00:00 -0400"
    message["Message-ID"] = "<issue-1@example.com>"
    message.set_content("Plain body")
    message.add_alternative("<html><body><h2>Hello</h2></body></html>", subtype="html")

    newsletter = parse_newsletter(message)

    assert newsletter.message_id == "<issue-1@example.com>"
    assert newsletter.subject == "A Good Issue"
    assert newsletter.source == "Daily Example"
    assert newsletter.sent_at.strftime("%A") == "Tuesday"
    assert "<h2>Hello</h2>" in newsletter.html


def test_sanitize_filename_removes_forbidden_characters() -> None:
    assert sanitize_filename('A/B: "Issue"? - Source - Friday') == (
        "A-B- -Issue-- - Source - Friday"
    )


def test_parse_since_accepts_github_timestamp() -> None:
    since = parse_since("2026-06-17T09:17:03Z")

    assert since == datetime(2026, 6, 17, 9, 17, 3, tzinfo=timezone.utc)


def test_default_label_matches_nested_gmail_label() -> None:
    assert DEFAULT_LABEL == "Blogs/Kindle"


def test_load_dotenv_parses_quoted_values(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        'KINDLE_EMAIL="reader@example.com"\n'
        'GMAIL_ADDRESS="you@gmail.com"\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("KINDLE_EMAIL", raising=False)
    monkeypatch.delenv("GMAIL_ADDRESS", raising=False)

    load_dotenv(env_path)

    assert os.environ["KINDLE_EMAIL"] == "reader@example.com"
    assert os.environ["GMAIL_ADDRESS"] == "you@gmail.com"


def test_build_epub_drops_links_and_creates_expected_name(tmp_path: Path) -> None:
    newsletter = Newsletter(
        message_id="<issue-2@example.com>",
        subject="Market Notes",
        source="Example News",
        sent_at=datetime(2026, 6, 17, tzinfo=timezone.utc),
        html='<html><body><p>Read <a href="https://example.com">this</a>.</p></body></html>',
        images_by_cid={},
    )

    epub_path = build_epub(newsletter, tmp_path, include_remote_images=False)

    assert epub_path.name == "Market Notes - Example News - Wednesday.epub"
    assert epub_path.exists()
    assert epub_path.stat().st_size > 0


def test_prepare_html_extracts_native_substack_article_content() -> None:
    html = (
        "<html><body>"
        '<table class="email-body-container"><tr><td>'
        "<p>Email header outside the article.</p>"
        '<div class="body markup">'
        "<p>First article paragraph.</p>"
        '<div class="subscribe-widget">Subscribe prompt</div>'
        '<figure><table class="image-wrapper"><tr><td>'
        '<img src="https://example.com/chart.png" alt="Chart" />'
        "</td></tr></table></figure>"
        "<p>Second article paragraph.</p>"
        "</div></td></tr></table>"
        "<p>Email footer outside the article.</p>"
        "</body></html>"
    )

    soup = prepare_html(html)
    rendered = str(soup)

    assert "First article paragraph." in rendered
    assert "Second article paragraph." in rendered
    assert "Email header outside the article." not in rendered
    assert "Email footer outside the article." not in rendered
    assert "Subscribe prompt" not in rendered
    assert not soup.find_all("table")
    assert soup.find("img", src="https://example.com/chart.png") is not None


def test_build_epub_embeds_cid_images_and_removes_link_hrefs(tmp_path: Path) -> None:
    newsletter = Newsletter(
        message_id="<issue-3@example.com>",
        subject="Graphic Notes",
        source="Example News",
        sent_at=datetime(2026, 6, 18, tzinfo=timezone.utc),
        html=(
            '<html><body><p><a href="https://example.com">Story link</a></p>'
            '<img src="cid:logo-1" alt="Logo" /></body></html>'
        ),
        images_by_cid={
            "logo-1": (
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
                "image/png",
            )
        },
    )

    epub_path = build_epub(newsletter, tmp_path, include_remote_images=False)

    with ZipFile(epub_path) as archive:
        names = archive.namelist()
        chapter = archive.read("EPUB/chapter.xhtml").decode("utf-8")

    assert "EPUB/images/image-1.png" in names
    assert "https://example.com" not in chapter
    assert "Story link" in chapter


def test_build_epub_preserves_and_styles_blockquotes(tmp_path: Path) -> None:
    newsletter = Newsletter(
        message_id="<issue-4@example.com>",
        subject="Essay Notes",
        source="Example News",
        sent_at=datetime(2026, 6, 19, tzinfo=timezone.utc),
        html=(
            "<html><body>"
            "<blockquote><p>A native quote.</p></blockquote>"
            '<div style="border-left: 3px solid #ccc; padding-left: 12px;">'
            "<p>A styled newsletter quote.</p>"
            "</div>"
            "</body></html>"
        ),
        images_by_cid={},
    )

    epub_path = build_epub(newsletter, tmp_path, include_remote_images=False)

    with ZipFile(epub_path) as archive:
        chapter = archive.read("EPUB/chapter.xhtml").decode("utf-8")
        css = archive.read("EPUB/style/newsletter.css").decode("utf-8")

    assert "<blockquote><p>A native quote.</p></blockquote>" in chapter
    assert "<blockquote><p>A styled newsletter quote.</p></blockquote>" in chapter
    assert "border-left: 0.2em solid #777;" in css


def test_build_epub_constrains_quotes_inside_email_layout_tables(
    tmp_path: Path,
) -> None:
    newsletter = Newsletter(
        message_id="<issue-5@example.com>",
        subject="Synthetic IPO Pops",
        source="Example News",
        sent_at=datetime(2026, 6, 19, tzinfo=timezone.utc),
        html=(
            '<html style="width: 100%"><body style="width: 100%">'
            '<table width="550" style="max-width: 550px; width: 100%">'
            "<tr><td><blockquote><p>A quoted passage.</p></blockquote></td></tr>"
            "</table></body></html>"
        ),
        images_by_cid={},
    )

    epub_path = build_epub(newsletter, tmp_path, include_remote_images=False)

    with ZipFile(epub_path) as archive:
        chapter = archive.read("EPUB/chapter.xhtml").decode("utf-8")
        css = archive.read("EPUB/style/newsletter.css").decode("utf-8")

    assert '<table><tr><td><blockquote>' in chapter
    assert "table-layout: fixed;" in css
    assert "margin: 1em 0;" in css
    assert "word-wrap: break-word;" in css
