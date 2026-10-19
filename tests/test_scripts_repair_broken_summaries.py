import json

import pytest

from app.models import VideoKind
from app.repos import videos as videos_repo
from app.scripts import repair_broken_summaries as rbs
from tests.test_services_summary_repair import _GOOD_MD, BROKEN_RAW


async def _seed(db, vid, summary):
    await videos_repo.upsert_metadata(
        db, video_id=vid, url="u", title="t", description="",
        thumbnail_path=None, duration_seconds=None, kind=VideoKind.WEB,
    )
    if summary is not None:
        await videos_repo.set_summary(db, vid, summary, "m")


@pytest.mark.asyncio
async def test_dry_run_reports_but_does_not_write(db):
    await _seed(db, "broken", BROKEN_RAW)
    await _seed(db, "good", _GOOD_MD)
    await _seed(db, "hopeless", "*****]]]]]]****")
    result = await rbs.run_repair(db, confirm=False)
    assert result["checked"] == 3
    assert result["broken"] == 2
    assert result["repairable"] == 1
    assert result["unrepairable_ids"] == ["hopeless"]
    assert result["written"] == 0
    assert (await videos_repo.get(db, "broken")).summary == BROKEN_RAW


@pytest.mark.asyncio
async def test_confirm_writes_repaired_summary_and_missing_highlights(db):
    await _seed(db, "broken", BROKEN_RAW)
    result = await rbs.run_repair(db, confirm=True)
    assert result["written"] == 1
    video = await videos_repo.get(db, "broken")
    assert video.summary == _GOOD_MD
    assert json.loads(await videos_repo.get_highlights(db, "broken") or "[]")[0][
        "rank"
    ] == 1


@pytest.mark.asyncio
async def test_confirm_keeps_existing_highlights(db):
    await _seed(db, "broken", BROKEN_RAW)
    await videos_repo.set_highlights(db, "broken", "[]")
    await rbs.run_repair(db, confirm=True)
    assert await videos_repo.get_highlights(db, "broken") == "[]"


def test_mode_requires_confirm_yes(monkeypatch):
    monkeypatch.delenv("CONFIRM", raising=False)
    monkeypatch.setenv("DRY_RUN", "yes")
    assert rbs.confirm_from_env() is False
    monkeypatch.setenv("CONFIRM", "yes")
    monkeypatch.delenv("DRY_RUN", raising=False)
    assert rbs.confirm_from_env() is True
    monkeypatch.setenv("DRY_RUN", "yes")
    assert rbs.confirm_from_env() is False
