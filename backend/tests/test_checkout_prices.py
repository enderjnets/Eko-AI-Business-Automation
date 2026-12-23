"""Checkout must never charge a price other than the one advertised.

Until 2026-12-22 a missing v2 price silently fell back to the old
$199/$299/$399 prices, whatever the plan or billing cycle.
"""

import pytest

from app.api.v1 import checkout


@pytest.fixture
def prices(monkeypatch):
    for plan in ("STARTER", "GROWTH", "ENTERPRISE"):
        monkeypatch.setattr(checkout.settings, f"STRIPE_PRICE_{plan}", f"old_{plan}")
        for cycle in ("MONTHLY", "ANNUAL"):
            monkeypatch.setattr(checkout.settings, f"STRIPE_PRICE_{plan}_{cycle}", "")

    def configure(name, value):
        monkeypatch.setattr(checkout.settings, f"STRIPE_PRICE_{name}", value)

    return configure


@pytest.mark.parametrize("plan", ["starter", "growth", "enterprise"])
def test_never_falls_back_to_old_prices(prices, plan):
    assert checkout._resolve_price_id(plan, "monthly", None) == (None, plan)


def test_annual_does_not_use_monthly_price(prices):
    prices("STARTER_MONTHLY", "new_monthly")
    assert checkout._resolve_price_id("starter", "monthly", None)[0] == "new_monthly"
    assert checkout._resolve_price_id("starter", "annual", None)[0] is None


def test_growth_vertical_uses_its_price_or_the_growth_one(prices):
    prices("GROWTH_MONTHLY", "growth")
    assert checkout._resolve_price_id("growth", "monthly", "accounting") == ("growth", "growth_accounting")
    prices("GROWTH_ACCOUNTING_MONTHLY", "accounting")
    assert checkout._resolve_price_id("growth", "monthly", "accounting")[0] == "accounting"
