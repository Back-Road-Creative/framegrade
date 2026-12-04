"""Pins today's mapping: "Northern Ireland" is GB in ``journal_day/regions.py`` ``_CODES``, so a
Northern Ireland day reel gets the United Kingdom's flag.

This test does not say that is right. Which flag Northern Ireland gets is a political choice and
the owner's call (raised 2026-12-04); the pin only makes sure the mapping never changes by
accident. If the owner decides otherwise, change ``_CODES`` and this test together.
"""

from __future__ import annotations

from gomoveshift.journal_day.regions import country_code
from gomoveshift.publishing.day_reels import flag_code


def test_northern_ireland_maps_to_gb_today():
    assert country_code("Northern Ireland") == "GB"
    assert country_code(" northern ireland ") == "GB"


def test_a_northern_ireland_day_reel_gets_the_gb_flag_today():
    assert flag_code("Northern Ireland") == "GB"
