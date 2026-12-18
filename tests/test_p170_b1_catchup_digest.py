"""P170 B1: after the raw-log tail fix Argus catches up nine days of HA events at once. Those old lines belong in Qdrant
(the history) but not in Jang's digest, which is read as «what is happening now»."""

from datetime import UTC, datetime, timedelta

import kaare_argus


def test_a_fresh_event_goes_to_the_digest():
    now = datetime(2026, 11, 29, 15, 0, tzinfo=UTC)
    assert kaare_argus.fresh_for_digest(now - timedelta(seconds=30), now)


def test_a_caught_up_old_event_stays_out_of_the_digest():
    now = datetime(2026, 11, 29, 15, 0, tzinfo=UTC)
    assert not kaare_argus.fresh_for_digest(now - timedelta(days=8), now)


def test_an_event_without_a_time_counts_as_fresh():
    assert kaare_argus.fresh_for_digest(None, datetime(2026, 11, 29, 15, 0, tzinfo=UTC))
