"""HLS key rotation over one media playlist.

Every segment names its media sequence number, its duration, its key, its
initialisation vector and its discontinuity flag.  The walk is parse, sequence,
iv, rotation and emit: parsing closes the segment shape, the sequence stage
closes the media numbers against the recorded counter, the iv stage derives
the implicit vector from the sequence number and validates an explicit one,
rotation closes the key span and forces a new key across a discontinuity, and
emit publishes the vectors, the total duration and the next counter.  A
refusal stops at its own stage, keeps the stages already walked and hands the
caller's counters back untouched.
"""

from __future__ import annotations

import re

ERROR = "invalid media playlist"
STAGES = ("parse", "sequence", "iv", "rotation", "emit")
SEGMENT_FIELDS = ("seq", "dur", "key", "iv", "disc")
MAX_SEGMENTS = 24
MAX_SEQ = 2147483647
MAX_DUR = 60000
MAX_SPAN = 24
IV_HEX = 32
DIGITS = re.compile(r"[0-9]+")
KEY = re.compile(r"[a-z0-9]{1,8}")
IVTOK = re.compile(r"[0-9a-f]+")


def _text(value, limit):
    try:
        text = str(value).encode("ascii").decode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError(ERROR) from exc
    if not 1 <= len(text) <= limit:
        raise ValueError(ERROR)
    return text


def _int(value, low, high):
    text = _text(value, 12)
    if not DIGITS.fullmatch(text):
        raise ValueError(ERROR)
    if len(text) > 1 and text.startswith("0"):
        raise ValueError(ERROR)
    number = int(text)
    if not low <= number <= high:
        raise ValueError(ERROR)
    return number


def _summary(value):
    return dict(value) if isinstance(value, dict) else {}


def _counter(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_segments(text):
    """Decode the media segments, keeping their playlist order."""
    body = _text(text, 8192)
    segments = []
    for chunk in body.split("|"):
        fields = {}
        for part in chunk.split(";"):
            name, sep, value = part.partition("=")
            if not sep or name not in SEGMENT_FIELDS or name in fields or not value:
                raise ValueError(ERROR)
            fields[name] = value
        if len(fields) != len(SEGMENT_FIELDS):
            raise ValueError(ERROR)
        if not KEY.fullmatch(fields["key"]):
            raise ValueError(ERROR)
        vector = fields["iv"]
        if vector != "auto" and (not IVTOK.fullmatch(vector) or len(vector) % 2):
            raise ValueError(ERROR)
        if fields["disc"] not in ("0", "1"):
            raise ValueError(ERROR)
        segments.append(
            {
                "seq": _int(fields["seq"], 0, MAX_SEQ),
                "dur": _int(fields["dur"], 1, MAX_DUR),
                "key": fields["key"],
                "iv": vector,
                "disc": fields["disc"],
            }
        )
    if not 1 <= len(segments) <= MAX_SEGMENTS:
        raise ValueError(ERROR)
    return tuple(segments)


def check_sequence(segments, state):
    """Close the media sequence numbers against the recorded counter."""
    expected = _counter(_summary(state).get("next_seq", 0))
    for segment in segments:
        if segment["seq"] < expected:
            return {"state": "rejected", "reason": "seq_replay", "next_seq": expected}
        if segment["seq"] > expected:
            return {"state": "rejected", "reason": "seq_gap", "next_seq": expected}
        expected += 1
    return {"state": "ok", "reason": "", "next_seq": expected}


def iv_for(seq, vector):
    """Return the initialisation vector, deriving it from the sequence."""
    if vector != "auto":
        if not IVTOK.fullmatch(vector) or len(vector) != IV_HEX:
            raise ValueError(ERROR)
        return "%032x" % int(vector, 16)
    return "%032x" % seq


def check_rotation(segments, policy):
    """Close the key span and force a new key across a discontinuity."""
    try:
        span = int(policy.get("span", 3))
    except (AttributeError, TypeError, ValueError):
        return {"state": "rejected", "reason": "bad_policy", "keys": ()}
    if not 1 <= span <= MAX_SPAN:
        return {"state": "rejected", "reason": "bad_policy", "keys": ()}
    run = 1
    previous = segments[0]["key"]
    for segment in segments[1:]:
        if segment["disc"] == "1" and segment["key"] == previous:
            return {"state": "rejected", "reason": "disc_no_rotate", "keys": ()}
        if segment["key"] == previous:
            run += 1
            if run > span:
                return {"state": "rejected", "reason": "key_span", "keys": ()}
        else:
            run = 1
            previous = segment["key"]
    keys = tuple(dict.fromkeys(segment["key"] for segment in segments))
    return {"state": "ok", "reason": "", "keys": keys}


def total_duration(segments):
    """Total the media duration of the segments."""
    return sum(segment["dur"] for segment in segments)


def _reject(result, stage, reason, state):
    result.update(
        state="rejected",
        stage=stage,
        reason=reason,
        stages=list(STAGES[: STAGES.index(stage) + 1]),
        ivs=(),
        total_ms=0,
        next_state=_summary(state),
    )
    return result


def process_playlist(text, policy=None, state=None):
    """Walk parse, sequence, iv, rotation and emit for one playlist."""
    policy = dict(policy) if isinstance(policy, dict) else {}
    state = _summary(state)
    result = {
        "state": "rejected",
        "stage": "parse",
        "reason": "",
        "stages": [],
        "ivs": (),
        "total_ms": 0,
        "next_state": _summary(state),
    }
    try:
        segments = parse_segments(text)
    except (TypeError, ValueError):
        return _reject(result, "parse", "malformed_playlist", state)
    numbered = check_sequence(segments, state)
    if numbered["state"] != "ok":
        return _reject(result, "sequence", numbered["reason"], state)
    vectors = []
    for segment in segments:
        try:
            vectors.append(iv_for(segment["seq"], segment["iv"]))
        except (TypeError, ValueError):
            return _reject(result, "iv", "bad_iv", state)
    rotated = check_rotation(segments, policy)
    if rotated["state"] != "ok":
        return _reject(result, "rotation", rotated["reason"], state)
    total = total_duration(segments)
    next_state = {
        "next_seq": numbered["next_seq"],
        "total_ms": _counter(state.get("total_ms", 0)) + total,
        "segments": _counter(state.get("segments", 0)) + len(segments),
        "keys": rotated["keys"],
    }
    result.update(
        state="accepted",
        stage="emit",
        reason="",
        stages=list(STAGES),
        ivs=tuple(vectors),
        total_ms=total,
        next_state=next_state,
    )
    return result