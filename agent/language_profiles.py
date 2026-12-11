"""
Which files a finding may name, as the platform decides it.

The platform refuses a whole submission with 422 when one finding names a file that is not a
source file of the task's language profiles: a test, a script, vendored code, documentation, a
file of another language, or a path with a `:line` suffix. These functions mirror its rules so
the agent can drop such a path before it submits.

`full_match` is a copy of the platform's glob matcher: a `**` segment matches any number of
folders, none included (at least one as the pattern's last segment), `*` and `?` stay within a
segment, and case is ignored.
"""

from collections.abc import Sequence
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from agent.types import LanguageProfile

# The platform's built-in documentation profile; its files are never a finding's files.
DOCS_PROFILE = "docs"

_ANY_SEGMENTS = "**"
_WILDCARDS = frozenset("*?[")


def full_match(path: str, pattern: str) -> bool:
    """Whether `pattern` matches the whole of `path`, case ignored."""
    return _matches(_segments(path), _segments(pattern))


def profile_of(path: str, profiles: Sequence[LanguageProfile]) -> LanguageProfile | None:
    """The first of `profiles` one of whose source patterns matches `path`, or None."""
    for profile in profiles:
        if any(full_match(path, pattern) for pattern in profile.source_patterns):
            return profile

    return None


def is_source_file(path: str, profiles: Sequence[LanguageProfile]) -> bool:
    """
    Whether `path` is a source file of one of `profiles` that the profile does not exclude: the
    first profile that matches decides, and a documentation file never counts.
    """
    profile = profile_of(path, profiles)
    if profile is None or profile.slug == DOCS_PROFILE:
        return False

    return not any(full_match(path, pattern) for pattern in profile.excluded_patterns)


def _segments(value: str) -> tuple[str, ...]:
    return tuple(segment.lower() for segment in PurePosixPath(value).parts)


def _matches(path: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    # `reached` holds how many path segments the pattern's segments so far can have consumed.
    reached = {0}
    last = len(pattern) - 1
    for index, pattern_segment in enumerate(pattern):
        if pattern_segment == _ANY_SEGMENTS:
            # A trailing `**` consumes at least one segment, as pathlib's does.
            first = min(reached) + (1 if index == last else 0)
            reached = set(range(first, len(path) + 1))
        else:
            reached = {
                position + 1
                for position in reached
                if position < len(path) and _segment_matches(path[position], pattern_segment)
            }
        if not reached:
            return False

    return len(path) in reached


def _segment_matches(path_segment: str, pattern_segment: str) -> bool:
    if _WILDCARDS.isdisjoint(pattern_segment):
        return path_segment == pattern_segment

    return fnmatchcase(path_segment, pattern_segment)
