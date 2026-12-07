"""The poller's waits: the platform's Retry-After, its rate limit, and failures."""

import pytest

from agent.poll_timing import (
    MARGIN_SECONDS,
    delay_after_failure,
    delay_after_listing,
    delay_after_rate_limit,
    parse_retry_after,
)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("60", 60),
        (" 3600 ", 3600),
        ("0", 0),
        (None, None),
        ("", None),
        ("soon", None),
        ("-5", None),
    ],
)
def test_parse_retry_after(header, expected):
    assert parse_retry_after(header) == expected


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        # Exactly the limit's average rate: the margin keeps the agent under it.
        ("60", 60 + MARGIN_SECONDS),
        ("1800", 1800 + MARGIN_SECONDS),
        ("3600", 3600 + MARGIN_SECONDS),
        # Out of the platform's range: kept within it.
        ("5", 60 + MARGIN_SECONDS),
        ("86400", 3600 + MARGIN_SECONDS),
        # Missing or unreadable: five minutes.
        (None, 300 + MARGIN_SECONDS),
        ("Wed, 21 Oct 2026 07:28:00 GMT", 300 + MARGIN_SECONDS),
    ],
)
def test_delay_after_listing(header, expected):
    assert delay_after_listing(header) == expected


def test_a_429_waits_at_least_a_minute_and_at_most_the_limit_window():
    delays = [delay_after_rate_limit(n) for n in range(1, 8)]

    assert delays == [d + MARGIN_SECONDS for d in (60, 120, 240, 480, 600, 600, 600)]


def test_failures_back_off_exponentially_to_a_cap():
    delays = [delay_after_failure(n) for n in range(1, 8)]

    assert delays == [d + MARGIN_SECONDS for d in (60, 120, 240, 480, 900, 900, 900)]


def test_a_long_outage_stays_at_the_cap():
    assert delay_after_failure(10_000) == 900 + MARGIN_SECONDS
