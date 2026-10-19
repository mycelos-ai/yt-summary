"""Find and repair stored summaries that hold a malformed LLM envelope.

Deterministic only (no LLM call): pulls the "summary" string out of the
stored blob, trims degenerate tails, and fills highlights_json when it
is still NULL. Items that cannot be salvaged are only listed by ID —
re-summarize them from the UI.

Usage (writes nothing unless CONFIRM=yes and DRY_RUN is not "yes"):
  DRY_RUN=yes python -m app.scripts.repair_broken_summaries
  CONFIRM=yes python -m app.scripts.repair_broken_summaries

Logs IDs and counts only, never summary content.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os

from app.config import Config
from app.db import connect, init_schema
from app.repos import videos as videos_repo
from app.services.highlight_parser import looks_broken, repair_summary_payload

log = logging.getLogger("repair_broken_summaries")


def confirm_from_env() -> bool:
    """Writes only with CONFIRM=yes; DRY_RUN=yes always wins."""
    if os.environ.get("DRY_RUN", "").lower() == "yes":
        return False
    return os.environ.get("CONFIRM", "").lower() == "yes"


async def run_repair(db, *, confirm: bool) -> dict:
    result: dict = {
        "checked": 0, "broken": 0, "repairable": 0, "written": 0,
        "unrepairable_ids": [],
    }
    cur = await db.execute(
        "SELECT id, summary, summary_model, highlights_json FROM videos "
        "WHERE summary IS NOT NULL AND summary != '' ORDER BY id"
    )
    rows = await cur.fetchall()
    for video_id, summary, model, highlights_json in rows:
        result["checked"] += 1
        if not looks_broken(summary):
            continue
        result["broken"] += 1
        repaired = repair_summary_payload(summary)
        if repaired is None:
            result["unrepairable_ids"].append(video_id)
            log.info("unrepairable: %s", video_id)
            continue
        result["repairable"] += 1
        new_summary, highlights = repaired
        fill_highlights = highlights is not None and highlights_json is None
        log.info(
            "%s %s (summary %d -> %d chars, highlights %s)",
            "repair" if confirm else "[dry-run] would repair",
            video_id, len(summary), len(new_summary),
            "filled" if fill_highlights else "unchanged",
        )
        if not confirm:
            continue
        # set_summary bumps updated_at so synced clients pick it up.
        await videos_repo.set_summary(db, video_id, new_summary, model or "")
        if fill_highlights:
            await videos_repo.set_highlights(
                db, video_id, json.dumps(highlights, ensure_ascii=False),
            )
        result["written"] += 1
    return result


async def _main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    confirm = confirm_from_env()
    config = Config.from_env()
    db = await connect(config)
    await init_schema(db)
    try:
        result = await run_repair(db, confirm=confirm)
        log.info("mode: %s", "CONFIRM" if confirm else "DRY_RUN")
        log.info("summary: %s", result)
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(_main())
