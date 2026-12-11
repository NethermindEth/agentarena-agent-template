"""
How long the poller waits before its next poll.

`GET /api/agents/competitions` allows 10 requests per 10 minutes per caller IP, shared by every
agent behind that IP, and its 429 carries no `Retry-After`. A successful answer's `Retry-After`
is the seconds until the list can change (60 to 3600), so the poller sleeps that long, plus a
margin: a hint of exactly 60 seconds would otherwise put an agent right at the limit.
"""

# Added to every wait, so the next request lands after the moment it was allowed, not on it.
MARGIN_SECONDS = 5

# The route's limit averages one request a minute; the platform also says to poll at least hourly.
MIN_INTERVAL_SECONDS = 60
MAX_INTERVAL_SECONDS = 3600

# When a successful answer has no readable `Retry-After`.
DEFAULT_INTERVAL_SECONDS = 300

# The longest wait while a listed contest is left to retry. `Retry-After` only says when the list
# changes, which for a live contest is its deadline, up to an hour away: a contest that failed in
# its last hour would otherwise never be tried again. Two polls in 10 minutes stay within the limit.
RETRY_INTERVAL_SECONDS = 300

# Rate limited: waiting a whole window always finds the limit reset.
RATE_LIMIT_WINDOW_SECONDS = 600

# No answer, or a server error: start at a minute and double, up to this.
FAILURE_BACKOFF_CAP_SECONDS = 900


def parse_retry_after(value: str | None) -> int | None:
    """`Retry-After` in whole seconds, or None when it is missing or not a number of seconds."""
    if value is None:
        return None

    try:
        seconds = int(value.strip())
    except ValueError:
        return None

    return seconds if seconds >= 0 else None


def delay_after_listing(retry_after: str | None) -> int:
    """
    The wait after a successful poll: the `Retry-After` hint, kept within 60 to 3600 seconds,
    plus the margin.
    """
    hint = parse_retry_after(retry_after)
    interval = DEFAULT_INTERVAL_SECONDS if hint is None else hint
    interval = max(MIN_INTERVAL_SECONDS, min(MAX_INTERVAL_SECONDS, interval))

    return interval + MARGIN_SECONDS


def delay_before_retry() -> int:
    """The longest wait after a poll that left a listed contest to retry, margin included."""
    return RETRY_INTERVAL_SECONDS + MARGIN_SECONDS


def delay_after_rate_limit(consecutive: int) -> int:
    """
    The wait after the `consecutive`-th 429 in a row: a minute, doubled each time up to the
    limit's whole window, plus the margin.
    """
    return _doubling(consecutive, RATE_LIMIT_WINDOW_SECONDS) + MARGIN_SECONDS


def delay_after_failure(consecutive: int) -> int:
    """
    The wait after the `consecutive`-th failure in a row (no answer, or a 5xx): a minute,
    doubled each time up to 15 minutes, plus the margin.
    """
    return _doubling(consecutive, FAILURE_BACKOFF_CAP_SECONDS) + MARGIN_SECONDS


def _doubling(consecutive: int, cap: int) -> int:
    """`MIN_INTERVAL_SECONDS` doubled for each repetition after the first, up to `cap`."""
    exponent = max(0, consecutive - 1)
    # Bounded, so a long outage does not build a huge number.
    return min(cap, MIN_INTERVAL_SECONDS * 2 ** min(exponent, 16))
