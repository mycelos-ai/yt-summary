"""Detection and deterministic repair of malformed summarizer output.

Fixtures are synthetic, modelled on a real failure: the model wrote a
mostly fine markdown summary inside the JSON envelope, then degenerated
into runs like `*****]****`, closed the string early with `",*"},`, and
appended a second, duplicated image_query / highlights object.
"""
import json

from app.services.highlight_parser import (
    looks_broken,
    parse_summary_payload,
    repair_summary_payload,
)

_GOOD_MD = (
    "## TL;DR\n"
    "A synthetic benchmark maps how much of the economy agents can do.\n\n"
    "## Key points\n"
    "- **Coverage**: the map spans many sectors.\n"
    "- Tasks are graded by experts.\n\n"
    "## Takeaway\n"
    "Progress is uneven across sectors."
)

# The degenerated envelope, as raw LLM text.
BROKEN_RAW = (
    '{ "summary": '
    + json.dumps(_GOOD_MD)[:-1]  # open string, no closing quote yet
    + "\\n\\n*****]****,*****]]]****"
    + '",*"},\n'
    + '"image_query": "economy map chart",\n'
    + '"highlights": [{"text": "Experts grade the tasks", "rank": 1, '
    + '"reason": "method"}]\n'
    + '{"image_query": "economy map chart", "highlights": [{"text": "dup",'
    + ' "rank": 2, "reason": "dup"}]}'
)


def test_parse_flags_broken_envelope_instead_of_returning_raw():
    summary, _ = parse_summary_payload(BROKEN_RAW)
    # Legacy behaviour stored the raw blob; the caller must be able to tell.
    assert looks_broken(summary)


def test_looks_broken_detects_json_envelope():
    assert looks_broken('{ "summary": "## TL;DR\\nx", "highlights": []')
    assert looks_broken('```json\n{"summary": "x"\n```')


def test_looks_broken_detects_degenerate_runs():
    assert looks_broken("## TL;DR\nFine text.\n\n*****]****")
    assert looks_broken("## TL;DR\nFine text ,,,,,,,,,, more")
    assert looks_broken('## TL;DR\nFine.\n",*"},\n"image_query": "x"')


def test_looks_broken_accepts_normal_markdown():
    assert not looks_broken(_GOOD_MD)
    assert not looks_broken("## A\n\n***\n\n## B\n- **bold** and *it*")
    assert not looks_broken("Code: `{\"a\": [1, 2]}` inline is fine.")
    assert not looks_broken("")


def test_repair_extracts_summary_and_trims_degenerate_tail():
    repaired = repair_summary_payload(BROKEN_RAW)
    assert repaired is not None
    summary, highlights = repaired
    assert summary == _GOOD_MD
    assert not looks_broken(summary)
    assert highlights == [
        {"text": "Experts grade the tasks", "rank": 1, "reason": "method"},
    ]


def test_repair_handles_unterminated_summary_string():
    raw = '{"summary": "## TL;DR\\nShort but real summary text here.\\n**]]]]]]]]'
    repaired = repair_summary_payload(raw)
    assert repaired is not None
    summary, highlights = repaired
    assert summary == "## TL;DR\nShort but real summary text here."
    assert highlights is None


def test_repair_returns_none_without_summary_key():
    assert repair_summary_payload('{"highlights": []}') is None
    assert repair_summary_payload("*****]]]]****") is None


def test_repair_returns_none_when_summary_is_only_garbage():
    assert repair_summary_payload('{"summary": "*****]****,,,,,,"}') is None


def test_repair_skips_invalid_first_highlights_and_takes_next():
    raw = (
        '{"summary": "## TL;DR\\nReal content goes here.", '
        '"highlights": [{"text": "a", "rank": ***]]]\n'
        '{"highlights": [{"text": "b", "rank": 2, "reason": "r"}]}'
    )
    summary, highlights = repair_summary_payload(raw)
    assert summary == "## TL;DR\nReal content goes here."
    assert highlights == [{"text": "b", "rank": 2, "reason": "r"}]


# --- summarize_with_highlights: repair → one LLM fix call → fail ----------

import pytest  # noqa: E402

from app.services import summarizer as summarizer_mod  # noqa: E402


def _patch_summarize(monkeypatch, raw: str) -> None:
    async def fake_summarize(**kwargs):
        return raw
    monkeypatch.setattr(summarizer_mod, "summarize", fake_summarize)


def _patch_completion(monkeypatch, replies: list[str]) -> list[dict]:
    calls: list[dict] = []

    async def fake_completion(**kwargs):
        calls.append(kwargs)
        return replies.pop(0)
    monkeypatch.setattr(summarizer_mod, "_completion", fake_completion)
    return calls


@pytest.mark.asyncio
async def test_summarize_repairs_deterministically_without_llm(monkeypatch):
    _patch_summarize(monkeypatch, BROKEN_RAW)
    calls = _patch_completion(monkeypatch, [])
    summary, highlights = await summarizer_mod.summarize_with_highlights(
        transcript="t", model="m", api_key="k", base_url=None,
    )
    assert summary == _GOOD_MD
    assert highlights and highlights[0]["rank"] == 1
    assert calls == []


@pytest.mark.asyncio
async def test_summarize_falls_back_to_one_llm_fix_call(monkeypatch):
    _patch_summarize(monkeypatch, "## TL;DR\nText.\n*****]]]]]]****")
    fixed = json.dumps({"summary": "## TL;DR\nText.", "highlights": []})
    calls = _patch_completion(monkeypatch, [fixed])
    summary, highlights = await summarizer_mod.summarize_with_highlights(
        transcript="t", model="m", api_key="k", base_url="http://proxy",
    )
    assert summary == "## TL;DR\nText."
    assert highlights == []
    assert len(calls) == 1
    assert calls[0]["model"] == "m"
    assert calls[0]["base_url"] == "http://proxy"


@pytest.mark.asyncio
async def test_summarize_raises_when_fix_call_is_still_broken(monkeypatch):
    _patch_summarize(monkeypatch, "## TL;DR\nText.\n*****]]]]]]****")
    calls = _patch_completion(monkeypatch, ['{"summary": "*****]]]]]]"'])
    with pytest.raises(summarizer_mod.SummaryOutputError):
        await summarizer_mod.summarize_with_highlights(
            transcript="t", model="m", api_key="k", base_url=None,
        )
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_summary_output_error_message_has_no_content(monkeypatch):
    _patch_summarize(monkeypatch, "SECRET-CONTENT *****]]]]]]****")
    _patch_completion(monkeypatch, ["SECRET-CONTENT ******]]]]]]"])
    with pytest.raises(summarizer_mod.SummaryOutputError) as exc:
        await summarizer_mod.summarize_with_highlights(
            transcript="t", model="m", api_key="k", base_url=None,
        )
    assert "SECRET" not in str(exc.value)


@pytest.mark.asyncio
async def test_summarize_keeps_plain_markdown_without_extra_call(monkeypatch):
    _patch_summarize(monkeypatch, _GOOD_MD)
    calls = _patch_completion(monkeypatch, [])
    summary, highlights = await summarizer_mod.summarize_with_highlights(
        transcript="t", model="m", api_key="k", base_url=None,
    )
    assert summary == _GOOD_MD
    assert highlights is None
    assert calls == []
