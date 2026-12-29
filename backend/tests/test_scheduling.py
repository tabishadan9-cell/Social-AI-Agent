from datetime import UTC, datetime

import pytest

from app.services.scheduling import local_time, next_occurrence, propose


def test_schedule_accepts_only_unambiguous_local_time():
    assert local_time("2035-01-01T10:00", "Asia/Karachi") == datetime(2035, 1, 1, 5, tzinfo=UTC)
    for value in ("2026-03-08T02:30", "2026-11-01T01:30"):
        with pytest.raises(ValueError, match="clock change"):
            local_time(value, "America/New_York")


@pytest.mark.parametrize("cadence,minimum", [("daily", 1), ("weekly", 7), ("monthly", 28)])
def test_recurring_distribution_uses_distinct_approved_drafts(cadence, minimum):
    state = {
        "accounts": [{"id": "account", "platform": "LinkedIn", "enabled": True,
                      "permissions": {"post": True, "schedule": True}}],
        "posts": [{"id": key, "title": key, "status": "Draft", "platform": "LinkedIn", "approval": "Approved"}
                  for key in ("first", "second")],
    }
    first, second = propose(state, ["first", "first", "second"], cadence)
    assert first["post_id"] == "first" and second["post_id"] == "second"
    gap = datetime.fromisoformat(second["scheduled_at"]) - datetime.fromisoformat(first["scheduled_at"])
    assert gap.days >= minimum
    state["posts"][1]["approval"] = "Pending"
    with pytest.raises(ValueError, match="approved"):
        propose(state, ["second"])


def test_monthly_anchor_clamps_to_last_day():
    january = datetime(2027, 1, 31, 17, tzinfo=UTC)
    assert next_occurrence(january, "monthly") == datetime(2027, 2, 28, 17, tzinfo=UTC)
