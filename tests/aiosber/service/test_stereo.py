"""Topology is based on explicit Gateway links only."""

import pytest

from custom_components.sberhome.aiosber.service.stereo import index_pairs
from tests.stereo_fixtures import DIGEST, member, parent, snapshot


def pairs(homes=None, **overrides):
    devices = snapshot(**overrides)
    return index_pairs(devices, {**dict.fromkeys(devices, "H"), **(homes or {})})


def test_pair_without_children_list_and_channel_swap():
    pair = pairs()["P"]
    assert (pair.status, pair.left_id, pair.right_id, pair.pair_id) == (
        "confirmed",
        "L",
        "R",
        DIGEST,
    )
    swapped = pairs(L=member(channel="right"), R=member("R", "b" * 24, "left"))["P"]
    assert (swapped.left_id, swapped.right_id, swapped.pair_id) == ("R", "L", DIGEST)
    assert not pairs(P=None)
    assert pairs(P=parent(device_info={"model": "other"})) == {}
    two = pairs(
        P2=parent(id="P2"),
        U=member("U", "c" * 24, "left", "P2"),
        V=member("V", "d" * 24, "right", "P2"),
    )
    assert two["P"] == pair and two["P2"].pair_id and two["P2"].pair_id != DIGEST


@pytest.mark.parametrize(
    "changes",
    [
        {"R": None},
        {"L": member(serial=None)},
        {"L": member(channel="none")},
        {"L": member(reported_state=[])},
        {"homes": {"P": None}},
        {"homes": {"R": None}},
    ],
)
def test_incomplete(changes):
    pair = pairs(**changes)["P"]
    assert pair.status == "incomplete" and pair.pair_id is None


@pytest.mark.parametrize(
    "changes",
    [
        {"R": member("R", "b" * 24, "left")},
        {"R": member("R", "a" * 24, "right")},
        {"P": parent(parent_id="L")},
        {"L": member(device_info={"model": "other"})},
        {"homes": {"L": "other"}},
        {"T": member("T", "t" * 24)},
        {"L": member(channel="mono")},
        {"L": member(serial="c" * 24)},
    ],
)
def test_conflict(changes):
    pair = pairs(**changes)["P"]
    assert pair.status == "conflict" and pair.left_id is pair.right_id is pair.pair_id is None
