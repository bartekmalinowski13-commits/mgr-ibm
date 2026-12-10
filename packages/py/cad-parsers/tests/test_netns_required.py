"""BOMAGENT_REQUIRE_NETNS (T-07): CI makes the best-effort network isolation test mandatory."""

from __future__ import annotations

import pytest

from bomagent_cad.sandbox import netns_required


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, False),
        ({"BOMAGENT_REQUIRE_NETNS": "0"}, False),
        ({"BOMAGENT_REQUIRE_NETNS": ""}, False),
        ({"BOMAGENT_REQUIRE_NETNS": "1"}, True),
        ({"BOMAGENT_REQUIRE_NETNS": "true"}, True),
    ],
)
def test_only_an_explicit_one_or_true_makes_netns_mandatory(env, expected) -> None:
    assert netns_required(env) is expected
