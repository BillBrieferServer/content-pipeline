"""Daily email delivery — HTML email with embedded images to Steve."""
import asyncio
import logging
import os
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage

import aiosmtplib
from dotenv import load_dotenv
from jinja2 import Environment, FileSystemLoader

import sys
sys.path.insert(0, "/opt/content-pipeline")
from database import fetch_all, execute

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("email_delivery")

TEMPLATE_DIR = "/opt/content-pipeline/templates"


def today_formatted():
    return datetime.now().strftime("%B %d, %Y")


async def get_unsent_pieces_grouped():
    """Get unsent content pieces grouped by processed_item, with source info."""
    rows = await fetch_all(
        """SELECT cp.*, pi.categories, pi.summary, pi.tone,
                  ri.external_url AS source_url, ri.title AS source_title,
                  s.name AS source_name, ri.published_at
           FROM content.content_pieces cp
           JOIN content.processed_items pi ON cp.processed_item_id = pi.id
           JOIN content.raw_items ri ON pi.raw_item_id = ri.id
           JOIN content.sources s ON ri.source_id = s.id
           WHERE cp.emailed_at IS NULL
           ORDER BY pi.categories, cp.processed_item_id, cp.content_type"""
    )
    return rows


async def get_pipeline_stats():
    """Get stats for the footer."""
    stats = {}
    row = await fetch_all("SELECT COUNT(*) as cnt FROM content.sources WHERE active = true")
    stats["sources"] = row[0]["cnt"] if row else 0

    row = await fetch_all(
        "SELECT COUNT(*) as cnt FROM content.raw_items WHERE discovered_at::date = CURRENT_DATE"
    )
    stats["discovered"] = row[0]["cnt"] if row else 0

    row = await fetch_all(
        "SELECT COUNT(*) as cnt FROM content.processed_items WHERE processed_at::date = CURRENT_DATE"
    )
    stats["processed"] = row[0]["cnt"] if row else 0

    row = await fetch_all(
        "SELECT COUNT(*) as cnt FROM content.raw_items WHERE discarded = true AND discovered_at::date = CURRENT_DATE"
    )
    stats["discarded"] = row[0]["cnt"] if row else 0

    return stats


def group_pieces_by_item_and_category(pieces):
    """Group pieces into items, each with its three formats, organized by category."""
    items_by_id = {}
    for p in pieces:
        pid = p["processed_item_id"]
        if pid not in items_by_id:
            items_by_id[pid] = {
                "processed_item_id": pid,
                "categories": p["categories"],
                "summary": p["summary"],
                "source_url": p["source_url"],
                "source_title": p["source_title"],
                "source_name": p["source_name"],
                "published_at": p.get("published_at"),
                "image_path": p.get("image_path"),
                "formats": {},
            }
        items_by_id[pid]["formats"][p["content_type"]] = {
            "headline": p["headline"],
            "hook": p["hook"],
            "body": p["body"],
            "target_audience": p.get("target_audience", "general"),
        }
        # Pick up image_path from any format that has it
        if p.get("image_path") and not items_by_id[pid]["image_path"]:
            items_by_id[pid]["image_path"] = p["image_path"]

    # Group by primary category
    by_category = {}
    for item in items_by_id.values():
        cats = item["categories"] or ["uncategorized"]
        primary = cats[0] if isinstance(cats, list) else "uncategorized"
        by_category.setdefault(primary, []).append(item)

    # Sort by priority order
    CATEGORY_ORDER = [
        "lessons_learned", "procurement", "ces_relevant",
        "public_policy", "idaho_local", "how_to",
        "leadership", "good_news",
    ]
    sorted_cats = {}
    for cat in CATEGORY_ORDER:
        if cat in by_category:
            sorted_cats[cat] = by_category[cat]
    for cat in by_category:
        if cat not in sorted_cats:
            sorted_cats[cat] = by_category[cat]
    return sorted_cats


def render_daily_email(pieces, stats):
    """Render the daily email HTML."""
    grouped = group_pieces_by_item_and_category(pieces)
    total_items = sum(len(items) for items in grouped.values())

    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR))
    template = env.get_template("daily_email.html")
    return template.render(
        date=today_formatted(),
        total_items=total_items,
        grouped=grouped,
        stats=stats,
    )


def render_empty_email(stats):
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR))
    template = env.get_template("empty_day.html")
    return template.render(date=today_formatted(), stats=stats)


async def send_email_with_images(to: str, subject: str, html: str, inline_images: dict):
    """Send HTML email with inline CID images via SMTP."""
    msg = MIMEMultipart("related")
    msg["Subject"] = subject
    msg["From"] = os.getenv("SMTP_FROM", "steve@quietimpact.ai")
    msg["To"] = to

    msg.attach(MIMEText(html, "html"))

    # Attach inline images
    for cid, filepath in inline_images.items():
        if os.path.exists(filepath):
            with open(filepath, "rb") as f:
                img = MIMEImage(f.read())
                img.add_header("Content-ID", f"<{cid}>")
                img.add_header("Content-Disposition", "inline", filename=os.path.basename(filepath))
                msg.attach(img)

    await aiosmtplib.send(
        msg,
        hostname=os.getenv("SMTP_HOST"),
        port=int(os.getenv("SMTP_PORT", 587)),
        username=os.getenv("SMTP_USER"),
        password=os.getenv("SMTP_PASS"),
        start_tls=True,
    )


async def log_email(piece_count: int, subject: str, status: str = "sent"):
    await execute(
        """INSERT INTO content.email_log (piece_count, subject, status)
           VALUES (:cnt, :subj, :status)""",
        {"cnt": piece_count, "subj": subject, "status": status}
    )


async def mark_pieces_emailed(pieces):
    ids = [p["id"] for p in pieces]
    if ids:
        # Use a single UPDATE with ANY
        await execute(
            "UPDATE content.content_pieces SET emailed_at = now() WHERE id = ANY(:ids)",
            {"ids": ids}
        )


async def send_daily_email():
    steve_email = os.getenv("STEVE_EMAIL", "steve@quietimpact.ai")
    pieces = await get_unsent_pieces_grouped()
    stats = await get_pipeline_stats()

    subject = f"The County Desk — {today_formatted()}"

    if not pieces:
        subject += " — Quiet day"
        html = render_empty_email(stats)
        inline_images = {}
    else:
        html = render_daily_email(pieces, stats)
        # Collect inline images
        inline_images = {}
        seen_pids = set()
        for p in pieces:
            pid = p["processed_item_id"]
            if pid not in seen_pids and p.get("image_path") and os.path.exists(p["image_path"]):
                inline_images[f"img_{pid}"] = p["image_path"]
                seen_pids.add(pid)

    try:
        await send_email_with_images(steve_email, subject, html, inline_images)
        await log_email(len(pieces), subject, "sent")
        await mark_pieces_emailed(pieces)
        log.info(f"Email sent: {subject} ({len(pieces)} pieces)")
    except Exception as e:
        log.error(f"Email delivery failed: {e}")
        await log_email(len(pieces), subject, "failed")


if __name__ == "__main__":
    asyncio.run(send_daily_email())
