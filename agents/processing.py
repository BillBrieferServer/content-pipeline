"""Agent 2: Processing — Anthropic API scoring, tagging, filtering. Top 3 only."""
import asyncio
import json
import logging
import os

import anthropic
from dotenv import load_dotenv

import sys
sys.path.insert(0, "/opt/content-pipeline")
from database import fetch_all, execute, insert_returning_id

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("processing")

PROCESSING_SYSTEM_PROMPT = """You are an editorial analyst for Steve Brown, CES Regional Manager
for Idaho and founder of Quiet Impact. Steve covers cooperative
purchasing for Idaho's 1,300+ political subdivisions — counties,
cities, school districts, fire districts, highway districts, and
special districts.

Evaluate each raw content item and return a JSON array with one object per item:

For each item, return:
1. relevance_score (0.0-1.0): How relevant is this to Steve's
   audience of Idaho local government officials?
2. categories (array): Tag all that apply:
   - procurement
   - lessons_learned (legal trouble, violations, ethics issues,
     audit findings — anything that teaches officials what NOT to do)
   - public_policy
   - good_news
   - leadership
   - idaho_local
   - ces_relevant
   - how_to
3. summary (string): 2-3 sentences, factual
4. key_facts (object): entities mentioned, dollar amounts, dates,
   statutes referenced, jurisdiction names, official titles
5. suggested_angle (string): One sentence — how Steve could connect
   this to his work with Idaho officials or CES
6. tone (string): informational, cautionary, celebratory, advisory,
   or opinion

DISCARD items below 0.3 relevance with a brief discard_reason.

For lessons_learned items: extract the specific statute or regulation
at issue, what went wrong, and what the preventive action would have
been. If cooperative purchasing compliance (Idaho Code section 67-2807)
would have been relevant, note that.

Steve's audience cares about: saving money, staying compliant,
protecting their entities, doing right by their communities, and
not getting blindsided by legislative changes. They do NOT care
about: partisan politics, national culture wars, or corporate
press releases with no local relevance.

CATEGORY DEFINITIONS — BE PRECISE:
- lessons_learned: ONLY for situations where a public official or
  entity actually got in trouble — charged, fined, audited, sued,
  sanctioned, or formally investigated. A scam warning is NOT
  lessons_learned. A budget shortfall is NOT lessons_learned.
  The test: did someone face actual consequences for a specific action
  or failure? If yes, lessons_learned. If no, use a different tag.
- how_to: Practical guidance, tips, process advice. Scam prevention
  advice goes here, not lessons_learned.
- public_policy: Legislation, regulation, executive orders, policy
  changes. Things that change the rules.
- good_news: Positive outcomes, community wins, recognition. No
  procurement angle needed.
- idaho_local: Tag this IN ADDITION to other categories when the
  story is about a specific Idaho entity. Do not use as standalone
  unless nothing else fits.

SCORING CALIBRATION:
- 0.9-1.0: Directly about Idaho procurement, CES, or a specific Idaho jurisdiction Steve works with
- 0.7-0.8: Idaho local government news with clear operational relevance (budgets, facilities, personnel authority, compliance)
- 0.5-0.6: General government topics with solid lessons for Idaho officials (ethics cases, procurement fraud, governance best practices)
- 0.3-0.4: Tangentially related — general education news, national policy without Idaho-specific relevance, routine announcements
- Below 0.3: No connection to Steve's work or audience

Be selective. Steve only sees the top 3 items each day. Score honestly so the ranking puts the best content on top. If a story requires heavy stretching to connect to procurement or local government operations, score it below 0.5.

Return ONLY valid JSON — no markdown fencing, no explanation."""


def chunk(items, size):
    for i in range(0, len(items), size):
        yield items[i:i + size]


async def get_unprocessed_raw_items():
    return await fetch_all(
        """SELECT id, source_id, external_url, title, raw_text, published_at
           FROM content.raw_items
           WHERE processed = false AND discarded = false
           ORDER BY id"""
    )


async def mark_processed(raw_item_id: int):
    await execute(
        "UPDATE content.raw_items SET processed = true WHERE id = :id",
        {"id": raw_item_id}
    )


async def mark_discarded(raw_item_id: int, reason: str):
    await execute(
        """UPDATE content.raw_items
           SET processed = true, discarded = true, discard_reason = :reason
           WHERE id = :id""",
        {"id": raw_item_id, "reason": reason}
    )


async def insert_processed_item(raw_item_id: int, result: dict):
    await execute(
        """INSERT INTO content.processed_items
           (raw_item_id, relevance_score, categories, summary, key_facts, suggested_angle, tone)
           VALUES (:rid, :score, :cats, :summary, :facts, :angle, :tone)""",
        {
            "rid": raw_item_id,
            "score": result["relevance_score"],
            "cats": result["categories"],
            "summary": result["summary"],
            "facts": json.dumps(result.get("key_facts", {})),
            "angle": result.get("suggested_angle", ""),
            "tone": result.get("tone", "informational"),
        }
    )


async def is_duplicate_topic(client, new_summary: str, today_summaries: list) -> bool:
    """Check if this item covers the same story as something already processed today."""
    if not today_summaries:
        return False

    bullets = "\n".join(f"- {s}" for s in today_summaries)
    prompt = (
        "Compare this new article summary against the previously processed summaries from today.\n\n"
        f"New summary: {new_summary}\n\n"
        f"Previously processed today:\n{bullets}\n\n"
        "Is the new article covering the SAME story or event as any of the previous summaries? "
        "Answer with just YES or NO. YES means it is a duplicate topic even if the angle is slightly different."
    )

    response = await client.messages.create(
        model="claude-sonnet-4-20250514",
        max_tokens=10,
        messages=[{"role": "user", "content": prompt}],
    )
    return "YES" in response.content[0].text.strip().upper()


async def run_processing():
    client = anthropic.AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    unprocessed = await get_unprocessed_raw_items()
    log.info(f"Processing {len(unprocessed)} unprocessed items")

    if not unprocessed:
        log.info("Nothing to process")
        return

    # Collect all scored items across batches
    all_scored = []

    for batch in chunk(unprocessed, 10):
        items_text = []
        for i, item in enumerate(batch):
            items_text.append(
                f"--- ITEM {i+1} ---\n"
                f"Title: {item['title']}\n"
                f"URL: {item['external_url']}\n"
                f"Text: {(item['raw_text'] or '')[:1500]}\n"
            )

        prompt = (
            f"Evaluate these {len(batch)} content items. "
            f"Return a JSON array with exactly {len(batch)} objects.\n\n"
            + "\n".join(items_text)
        )

        try:
            response = await client.messages.create(
                model="claude-sonnet-4-20250514",
                max_tokens=4096,
                system=PROCESSING_SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}],
            )

            response_text = response.content[0].text.strip()
            if response_text.startswith("```"):
                response_text = response_text.split("\n", 1)[1]
                if response_text.endswith("```"):
                    response_text = response_text[:-3]

            results = json.loads(response_text)
            if not isinstance(results, list):
                results = [results]

            for item, result in zip(batch, results):
                score = result.get("relevance_score", 0)
                if score < 0.5:
                    reason = result.get("discard_reason", f"score {score:.2f} below 0.5")
                    await mark_discarded(item["id"], reason)
                    log.info(f"Discarded item {item['id']}: {reason}")
                else:
                    all_scored.append((item, result))
                    log.info(f"Scored item {item['id']}: {score:.2f}, cats={result.get('categories', [])}")
                await mark_processed(item["id"])

        except Exception as e:
            log.error(f"Batch processing failed: {e}")
            for item in batch:
                await mark_discarded(item["id"], f"Processing error: {e}")
                await mark_processed(item["id"])

    # Rank by relevance score, keep top 3
    all_scored.sort(key=lambda x: x[1]["relevance_score"], reverse=True)
    log.info(f"{len(all_scored)} items scored 0.5+, keeping top 3")

    # Semantic dedup on top candidates
    keep = []
    kept_summaries = []
    for item, result in all_scored:
        if len(keep) >= 3:
            break
        summary = result.get("summary", "")
        try:
            if await is_duplicate_topic(client, summary, kept_summaries):
                await mark_discarded(item["id"], "duplicate_topic: similar to item already selected today")
                log.info(f"Deduped item {item['id']}: duplicate topic")
                continue
        except Exception as e:
            log.warning(f"Dedup check failed for item {item['id']}: {e}, keeping item")
        keep.append((item, result))
        kept_summaries.append(summary)

    # Insert the keepers
    for item, result in keep:
        await insert_processed_item(item["id"], result)
        log.info(f"KEPT item {item['id']}: score={result['relevance_score']}, cats={result.get('categories', [])}")

    # Discard the rest
    kept_ids = {item["id"] for item, _ in keep}
    for idx, (item, result) in enumerate(all_scored):
        if item["id"] not in kept_ids:
            await mark_discarded(item["id"], f"ranked #{idx + 1}, only keeping top 3")

    log.info(f"Processing complete: {len(keep)} items kept")


if __name__ == "__main__":
    asyncio.run(run_processing())
