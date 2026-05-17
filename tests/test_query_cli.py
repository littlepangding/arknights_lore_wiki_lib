"""Unit tests for the CLI-side output-bounding helper in
`scripts.kb.query._bounded_output`. The helper is what stops a single
`grep` or `char appearances` call from flooding the agent context with
thousands of rows — its contract is: small inputs pass through, large
ones get truncated with a hint, `--count` reduces to a summary, and
`--group event` rolls up by event_id."""

from __future__ import annotations

from scripts.kb.query import _bounded_output, DEFAULT_LIMIT


def _rows(n: int, event_id: str = "act1") -> list[dict]:
    return [{"event_id": event_id, "idx": i} for i in range(n)]


def test_under_limit_passes_through_as_list():
    rows = _rows(5)
    out = _bounded_output(
        rows, limit=DEFAULT_LIMIT, all_flag=False, count_only=False, group_by_event=False,
    )
    assert out == rows


def test_over_limit_truncates_and_flags():
    rows = _rows(120)
    out = _bounded_output(
        rows, limit=50, all_flag=False, count_only=False, group_by_event=False,
    )
    assert isinstance(out, dict)
    assert out["total"] == 120
    assert out["shown"] == 50
    assert out["truncated"] is True
    assert out["rows"] == rows[:50]
    assert "hint" in out


def test_all_flag_disables_truncation():
    rows = _rows(120)
    out = _bounded_output(
        rows, limit=50, all_flag=True, count_only=False, group_by_event=False,
    )
    assert out == rows


def test_count_only_returns_summary():
    rows = _rows(7)
    out = _bounded_output(
        rows, limit=DEFAULT_LIMIT, all_flag=False, count_only=True, group_by_event=False,
    )
    assert out == {"total": 7}


def test_group_by_event_rolls_up():
    rows = (
        _rows(2, event_id="act1")
        + _rows(3, event_id="act2")
        + _rows(1, event_id="act3")
    )
    out = _bounded_output(
        rows, limit=DEFAULT_LIMIT, all_flag=False, count_only=False, group_by_event=True,
    )
    assert out["total"] == 6
    assert set(out["events"]) == {"act1", "act2", "act3"}
    assert out["events"]["act2"]["count"] == 3
    assert out["events"]["act2"]["shown"] == 3
    assert len(out["events"]["act2"]["rows"]) == 3


def test_group_by_event_per_group_limit():
    # Each group should be capped at --limit rows, so a flood under
    # one event can't blow the budget through the group view.
    rows = _rows(100, event_id="act1")
    out = _bounded_output(
        rows, limit=5, all_flag=False, count_only=False, group_by_event=True,
    )
    assert out["events"]["act1"]["count"] == 100
    assert out["events"]["act1"]["shown"] == 5
    assert len(out["events"]["act1"]["rows"]) == 5


def test_count_with_group_event_returns_per_event_counts():
    rows = _rows(2, "act1") + _rows(3, "act2")
    out = _bounded_output(
        rows, limit=DEFAULT_LIMIT, all_flag=False, count_only=True, group_by_event=True,
    )
    assert out == {"total": 5, "by_event": {"act1": 2, "act2": 3}}


class _AppearanceLike:
    """Dataclass-style row to verify the helper reads event_id off
    object attributes too, matching the char_appearances shape."""

    def __init__(self, event_id: str) -> None:
        self.event_id = event_id


def test_grouping_handles_dataclass_rows():
    rows = [_AppearanceLike("actA"), _AppearanceLike("actA"), _AppearanceLike("actB")]
    out = _bounded_output(
        rows, limit=DEFAULT_LIMIT, all_flag=False, count_only=True, group_by_event=True,
    )
    assert out == {"total": 3, "by_event": {"actA": 2, "actB": 1}}
