"""Task 3.9 (review follow-up): `DataVersion` and `build_context` refuse a naive `fetched_at`.

The four engine entry points already refuse one (test_context.py Z5). A naive datetime passed to
`datetime.astimezone` is read as the machine's LOCAL time, so building a `DataVersion` or a context
directly would otherwise give a `context_id` that depends on the machine's timezone. The check now
lives in `DataVersion` itself, so no path can build a context from a naive timestamp.

Expectations are written out from the specification, not from the code: 20:30 UTC on 2024-05-23
serializes as "2024-05-23T20:30:00.000000+00:00" (Q8), and the same instant at +02:00 or -04:00 is
the same value. The pinned digest of the fixed context below is SHA-256 of the canonical text
quoted in CONTEXT_TEXT, built the same way as the P1-P3 digests in test_context.py.
"""

import dataclasses
import hashlib
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from copilot.engine.context import DataVersion, build_context, data_version_entry

AWARE_UTC = datetime(2024, 5, 23, 20, 30, tzinfo=UTC)
NAIVE = datetime(2024, 5, 23, 20, 30)
PLUS_2 = timezone(timedelta(hours=2))
MINUS_4 = timezone(timedelta(hours=-4))

CONTEXT_TEXT = (
    '{"v":1,"data_version":[["AAA.DEMO","fetch-1","synthetic-test",'
    '"2024-05-23T20:30:00.000000+00:00"]],"valuation_session":"2024-05-23",'
    '"performance_window":null,"risk_window":null,"benchmark":"IDX.DEMO",'
    '"assumptions":["Holdings are valued at the raw close on 2024-05-23."]}'
)
CONTEXT_ID = hashlib.sha256(CONTEXT_TEXT.encode("utf-8")).hexdigest()


def version(fetched_at: datetime) -> DataVersion:
    return DataVersion("AAA.DEMO", "fetch-1", "synthetic-test", fetched_at)


def context(*versions: DataVersion):
    return build_context(
        versions,
        date(2024, 5, 23),
        None,
        None,
        "IDX.DEMO",
        ("Holdings are valued at the raw close on 2024-05-23.",),
    )


def test_d1_direct_construction_refuses_a_naive_timestamp():
    with pytest.raises(ValueError, match="fetched_at") as error:
        version(NAIVE)
    assert "AAA.DEMO" in str(error.value)


def test_d2_the_factory_still_refuses_a_naive_timestamp():
    with pytest.raises(ValueError, match="fetched_at"):
        data_version_entry("AAA.DEMO", "fetch-1", "synthetic-test", NAIVE)


def test_d3_replacing_a_timestamp_with_a_naive_one_is_refused():
    with pytest.raises(ValueError, match="fetched_at"):
        dataclasses.replace(version(AWARE_UTC), fetched_at=NAIVE)


def test_d4_an_aware_timestamp_is_held_in_utc():
    # 22:30+02:00 and 16:30-04:00 are both 20:30 UTC.
    for local in (
        datetime(2024, 5, 23, 22, 30, tzinfo=PLUS_2),
        datetime(2024, 5, 23, 16, 30, tzinfo=MINUS_4),
    ):
        held = version(local).fetched_at
        assert held == AWARE_UTC
        assert held.utcoffset() == timedelta(0)
        assert held.hour == 20  # the wall clock is UTC's, not the offset's


def test_d5_build_context_gives_the_same_id_for_the_same_instant_in_any_timezone():
    pinned = context(version(AWARE_UTC)).context_id
    assert pinned == CONTEXT_ID
    for local in (
        datetime(2024, 5, 23, 22, 30, tzinfo=PLUS_2),
        datetime(2024, 5, 23, 16, 30, tzinfo=MINUS_4),
    ):
        assert context(version(local)).context_id == CONTEXT_ID


def test_d6_a_different_instant_gives_a_different_id():
    later = AWARE_UTC + timedelta(microseconds=1)
    assert context(version(later)).context_id != CONTEXT_ID


def test_d7_the_naive_timestamp_never_reaches_build_context():
    # There is no way to hand build_context a DataVersion holding a naive timestamp: the
    # DataVersion cannot be built, so the id cannot depend on the machine's local timezone.
    with pytest.raises(ValueError, match="fetched_at"):
        context(version(NAIVE))
