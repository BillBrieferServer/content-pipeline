"""Nightly purge — clean DB rows and image files older than 7 days."""
import asyncio
import logging
import os
import shutil
from datetime import datetime, timedelta

import sys
sys.path.insert(0, "/opt/content-pipeline")
from database import execute
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("purge")

IMAGE_DIR = "/opt/content-pipeline/images"


async def run_purge():
    # CASCADE from raw_items deletes processed_items and content_pieces
    deleted_raw = await execute(
        "DELETE FROM content.raw_items WHERE discovered_at < now() - INTERVAL '7 days'"
    )

    deleted_logs = await execute(
        "DELETE FROM content.email_log WHERE sent_at < now() - INTERVAL '7 days'"
    )

    # Clean up image files older than 7 days
    cutoff = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
    if os.path.exists(IMAGE_DIR):
        for date_folder in sorted(os.listdir(IMAGE_DIR)):
            if date_folder < cutoff:
                shutil.rmtree(os.path.join(IMAGE_DIR, date_folder))
                log.info(f"Purged images for {date_folder}")

    log.info(f"Purged {deleted_raw} raw items, {deleted_logs} email logs")


if __name__ == "__main__":
    asyncio.run(run_purge())
