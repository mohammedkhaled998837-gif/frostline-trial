from datetime import date, datetime, timezone

import pytest

from frostline.errors import ValidationError
from frostline.timeutil import (
    add_days,
    date_range,
    days_between,
    format_ts,
    minutes_between,
    normalize_ts,
    parse_date,
    parse_ts,
)

UTC = timezone.utc


def test_format_and_parse_round_trip() -> None:
    moment = datetime(2026, 12, 26, 4, 30, 5, tzinfo=UTC)
    assert format_ts(moment) == "2026-12-26T04:30:05Z"
    assert parse_ts("2026-12-26T04:30:05Z") == moment


def test_parse_ts_converts_offsets_to_utc() -> None:
    assert normalize_ts("2026-12-26T06:30:00+02:00") == "2026-12-26T04:30:00Z"


def test_parse_ts_accepts_bare_date_as_midnight_utc() -> None:
    assert parse_ts("2026-12-26") == datetime(2026, 12, 26, tzinfo=UTC)


def test_parse_ts_rejects_naive_datetime() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        parse_ts("2026-12-26T04:30:00")


def test_parse_ts_rejects_garbage() -> None:
    with pytest.raises(ValidationError):
        parse_ts("next tuesday")


def test_format_ts_rejects_naive() -> None:
    with pytest.raises(ValidationError):
        format_ts(datetime(2026, 12, 26, 4, 30))


def test_parse_date() -> None:
    assert parse_date("2026-12-26") == date(2026, 12, 26)
    with pytest.raises(ValidationError):
        parse_date("26/12/2026")


def test_only_dashed_dates_parse_on_every_python() -> None:
    # date.fromisoformat accepts the compact YYYYMMDD form and week
    # dates only from Python 3.11. Both parsers reject every shape
    # other than YYYY-MM-DD, so the answer never depends on the
    # interpreter running the program.
    assert parse_date("2026-12-20") == date(2026, 12, 20)
    assert parse_ts("2026-12-20") == datetime(2026, 12, 20, tzinfo=UTC)
    for shape in ("20261220", "2026-W51-7", "2026/12/20", "2026-12-2"):
        with pytest.raises(ValidationError):
            parse_date(shape)
        with pytest.raises(ValidationError):
            parse_ts(shape)
    with pytest.raises(ValidationError):
        parse_ts("20261220T06:00:00Z")


def test_day_arithmetic() -> None:
    assert add_days(date(2026, 12, 26), 7) == date(2027, 1, 2)
    assert days_between(date(2026, 12, 26), date(2027, 1, 2)) == 7
    assert days_between(date(2027, 1, 2), date(2026, 12, 26)) == -7


def test_minutes_between_truncates_toward_zero() -> None:
    start = datetime(2026, 12, 26, 4, 0, tzinfo=UTC)
    end = datetime(2026, 12, 26, 5, 30, 45, tzinfo=UTC)
    assert minutes_between(start, end) == 90
    assert minutes_between(end, start) == -90


def test_date_range_inclusive() -> None:
    days = date_range(date(2026, 12, 30), date(2027, 1, 2))
    assert days == [date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 2)]
    with pytest.raises(ValidationError):
        date_range(date(2027, 1, 2), date(2026, 12, 30))
