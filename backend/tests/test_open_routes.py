"""Every API route needs a session unless it is listed here on purpose.

On 2026-12-22 /checkout/billing/{lead_id} returned any lead's email and
payments to anyone who tried numbers.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.staticfiles import StaticFiles

PUBLIC = {
    "/api/v1/auth/login", "/api/v1/auth/refresh",
    "/api/v1/auth/dev-login",  # refuses in production
    "/api/v1/leads/public", "/api/v1/calendar/book-demo", "/api/v1/chatty/waitlist",
    "/api/v1/settings/public/defaults",
    "/api/v1/proposals/public/{token}",  # the token in the client's link is the key
    "/api/v1/proposals/public/{token}/accept", "/api/v1/proposals/public/{token}/reject",
    "/api/v1/checkout/session", "/api/v1/checkout/session/{session_id}",  # clients pay here
    "/api/v1/webhooks/resend", "/api/v1/webhooks/calcom", "/api/v1/webhooks/unsubscribe",
    "/api/v1/webhooks/track/open", "/api/v1/webhooks/vapi", "/api/v1/webhooks/resend-inbound",
    "/api/v1/webhooks/stripe",
    "/api/v1/landing-pages/templates", "/api/v1/landing-pages/template-preview/{template_id}",
    "/api/v1/landing-pages/template-thumbnail/{template_id}.png", "/api/v1/landing-pages/track",
    "/api/v1/landing-pages/random", "/api/v1/landing-pages/public/active",
    "/api/v1/landing-pages/public/{slug}",
}


@pytest.fixture(scope="module")
def app():
    init = StaticFiles.__init__
    with patch.object(StaticFiles, "__init__", lambda self, **k: init(self, **{**k, "check_dir": False})):
        from app.main import app

        return app


def _calls(dependant):
    for dep in dependant.dependencies:
        yield getattr(dep.call, "__name__", "")
        yield from _calls(dep)


def test_no_route_is_open_by_accident(app):
    session_checks = {"get_current_user", "get_current_admin"}
    unprotected = {
        r.path for r in app.routes
        if r.path.startswith("/api/") and hasattr(r, "dependant")
        and not session_checks & set(_calls(r.dependant))
    }
    # Optional sessions return None instead of refusing, so they count as open.
    assert unprotected - PUBLIC == set()


@pytest.fixture
def billing():
    """Billing for lead 1, owned by user 7."""
    from app.api.v1 import checkout
    from app.core.security import get_current_user
    from app.db.base import get_db

    lead = SimpleNamespace(
        id=1, owner_id=7, assigned_to=None, business_name="Demo", email="demo@example.com",
        payment_plan=None, subscription_status=None, stripe_customer_id=None,
    )

    class Session:
        async def execute(self, statement):
            return SimpleNamespace(
                scalar_one_or_none=lambda: lead,
                scalars=lambda: SimpleNamespace(all=lambda: []),
            )

    app = FastAPI()
    app.include_router(checkout.router, prefix="/checkout")
    app.dependency_overrides[get_db] = lambda: Session()

    def client(user_id=None, role="agent"):
        app.dependency_overrides.pop(get_current_user, None)
        if user_id:
            app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
                id=user_id, email="u@example.com", is_superuser=False, role=SimpleNamespace(value=role)
            )
        return TestClient(app)

    return client


def test_billing_and_portal_need_a_session(billing):
    client = billing()
    assert client.get("/checkout/billing/1").status_code == 401
    from app.api.v1 import checkout

    with patch.object(checkout.settings, "STRIPE_SECRET_KEY", "x"):
        assert client.post("/checkout/portal", json={"lead_id": 1}).status_code == 401


def test_billing_is_visible_to_owner_and_admin_only(billing):
    assert billing(7).get("/checkout/billing/1").json()["email"] == "demo@example.com"
    assert billing(9, "admin").get("/checkout/billing/1").status_code == 200
    assert billing(9).get("/checkout/billing/1").status_code == 403
