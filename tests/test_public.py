"""Public smoke tests for HLS key rotation."""

from __future__ import annotations

import pytest

from hlsdrm import (
    STAGES,
    check_rotation,
    check_sequence,
    iv_for,
    parse_segments,
    process_playlist,
    total_duration,
)

PL = (
    "seq=0;dur=4000;key=k1;iv=auto;disc=0|"
    "seq=1;dur=4000;key=k1;iv=auto;disc=0|"
    "seq=2;dur=6000;key=k2;iv=auto;disc=0"
)
DISC = "seq=0;dur=4000;key=k1;iv=auto;disc=0|seq=1;dur=4000;key=k1;iv=auto;disc=1"
FLAT = "|".join(
    "seq=%d;dur=1000;key=k1;iv=auto;disc=0" % index for index in range(24)
)


def test_segment_shape_is_closed() -> None:
    segments = parse_segments(PL)
    assert segments[0] == {
        "seq": 0,
        "dur": 4000,
        "key": "k1",
        "iv": "auto",
        "disc": "0",
    }
    assert len(parse_segments(FLAT)) == 24
    assert parse_segments("seq=0;dur=60000;key=k1;iv=auto;disc=0")[0]["dur"] == 60000
    with pytest.raises(ValueError):
        parse_segments(FLAT + "|seq=24;dur=1000;key=k1;iv=auto;disc=0")
    with pytest.raises(ValueError):
        parse_segments("seq=0;dur=60001;key=k1;iv=auto;disc=0")


def test_vectors_derive_from_the_sequence() -> None:
    assert iv_for(0, "auto") == "00000000000000000000000000000000"
    assert iv_for(2, "auto") == "00000000000000000000000000000002"
    assert iv_for(0, "00112233445566778899aabbccddeeff") == (
        "00112233445566778899aabbccddeeff"
    )
    with pytest.raises(ValueError):
        iv_for(0, "00112233445566778899aabbccddee")


def test_sequence_closes_replay_and_gap() -> None:
    segments = parse_segments(PL)
    assert check_sequence(segments, {}) == {
        "state": "ok",
        "reason": "",
        "next_seq": 3,
    }
    assert check_sequence(segments, {"next_seq": 2}) == {
        "state": "rejected",
        "reason": "seq_replay",
        "next_seq": 2,
    }
    assert check_sequence(segments, {"next_seq": 1})["reason"] == "seq_replay"


def test_rotation_closes_span_and_discontinuity() -> None:
    segments = parse_segments(PL)
    assert check_rotation(segments, {"span": 3}) == {
        "state": "ok",
        "reason": "",
        "keys": ("k1", "k2"),
    }
    three = "|".join(
        "seq=%d;dur=1000;key=k1;iv=auto;disc=0" % index for index in range(3)
    )
    assert check_rotation(parse_segments(three), {"span": 3})["state"] == "ok"
    assert check_rotation(parse_segments(DISC), {"span": 3})["reason"] == "disc_no_rotate"
    four = "|".join(
        "seq=%d;dur=1000;key=k1;iv=auto;disc=0" % index for index in range(4)
    )
    assert check_rotation(parse_segments(four), {"span": 3})["reason"] == "key_span"


def test_playlist_walk_publishes_and_stops() -> None:
    outcome = process_playlist(PL, {"span": 3}, {})
    assert outcome["state"] == "accepted"
    assert outcome["stages"] == list(STAGES)
    assert outcome["ivs"] == (
        "00000000000000000000000000000000",
        "00000000000000000000000000000001",
        "00000000000000000000000000000002",
    )
    assert outcome["total_ms"] == 14000
    assert total_duration(parse_segments(PL)) == 14000
    assert outcome["next_state"] == {
        "next_seq": 3,
        "total_ms": 14000,
        "segments": 3,
        "keys": ("k1", "k2"),
    }
    denied = process_playlist(PL, {"span": 1}, {})
    assert denied["stage"] == "rotation"
    assert denied["reason"] == "key_span"
    assert denied["stages"] == ["parse", "sequence", "iv", "rotation"]
    assert denied["ivs"] == ()
    assert denied["total_ms"] == 0