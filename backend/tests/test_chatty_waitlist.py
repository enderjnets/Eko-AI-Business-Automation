"""Chatty's waiting list must stay apart from Eko's leads.

The page promises one email. POST /leads/public would enroll the person in
the nurture sequence and send the "AI analysis" email, so this list has its
own table and endpoint.
"""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from app.api.v1 import chatty
from app.db.base import get_db


class FakeSession:
    """Stands in for ON CONFLICT DO NOTHING ... RETURNING id."""

    def __init__(self):
        self.saved = {}
        self.phones = {}
        self.newsletter = set()
        self.answers = {}

    async def execute(self, statement):
        if statement.is_update:
            params = dict(statement.compile().params)
            email = params.pop("email_1")
            if "newsletter_at" in str(statement).split("WHERE")[0]:
                self.newsletter.add(email)
            elif email in self.saved:
                self.answers.setdefault(email, {}).update(params)
            return None
        compiled = statement.compile(dialect=postgresql.dialect())
        values = compiled.params
        is_new = values["email"] not in self.saved
        if is_new:
            self.saved[values["email"]] = values["language"]
            self.phones[values["email"]] = values["phone"]
            if values["wants_iphone"]:
                self.answers[values["email"]] = {"platform": values["platform"], "wants_iphone": True}
            if "now()" in str(compiled):
                self.newsletter.add(values["email"])

        class Result:
            def scalar_one_or_none(self):
                return 1 if is_new else None

        return Result()

    async def commit(self):
        pass


class FakeRedis:
    def __init__(self):
        self.counts = {}

    def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, key, seconds):
        pass


@pytest.fixture
def page():
    session, redis = FakeSession(), FakeRedis()
    app = FastAPI()
    app.include_router(chatty.router, prefix="/api/v1/chatty")
    app.dependency_overrides[get_db] = lambda: session
    with patch.object(chatty, "_redis_client", return_value=redis), patch.object(
        chatty.EmailOutreach, "send", new_callable=AsyncMock
    ) as send:
        client = TestClient(app)

        def join(email="ana@example.com", ip="1.1.1.1", **extra):
            return client.post(
                "/api/v1/chatty/waitlist",
                json={"email": email, **extra},
                headers={"cf-connecting-ip": ip},
            )

        join.client = client
        yield join, session, send


def test_saves_and_tells_only_the_owner(page):
    join, session, send = page
    assert join("Ana@Example.com", language="es").json() == {"status": "ok"}
    assert session.saved == {"ana@example.com": "es"}
    send.assert_awaited_once()
    assert send.await_args.kwargs["to_email"] != "ana@example.com"
    assert send.await_args.kwargs.get("lead_id") is None


def test_repeat_gets_same_answer_and_no_second_notice(page):
    join, session, send = page
    assert join().json() == join("ANA@example.com").json()
    assert len(session.saved) == 1
    assert send.await_count == 1


def test_rejects_bad_email(page):
    join, session, _ = page
    assert join("not-an-email").status_code == 422
    assert session.saved == {}


def test_bot_field_saves_nothing(page):
    join, session, send = page
    assert join(website="http://spam").status_code == 200
    assert session.saved == {}
    send.assert_not_awaited()


def test_limits_each_address_separately(page):
    join, _, _ = page
    codes = [join(f"p{i}@example.com").status_code for i in range(6)]
    assert codes == [200] * 5 + [429]
    assert join("other@example.com", ip="2.2.2.2").status_code == 200


def test_notices_stop_at_daily_limit_but_signups_are_kept(page):
    join, session, send = page
    for i in range(25):
        join(f"p{i}@example.com", ip=f"3.3.3.{i}")
    assert len(session.saved) == 25
    assert send.await_count == chatty.NOTICES_PER_DAY


def test_failed_notice_keeps_signup(page):
    join, session, send = page
    send.side_effect = RuntimeError("quota")
    assert join().status_code == 200
    assert "ana@example.com" in session.saved


def test_works_without_redis(page):
    join, session, _ = page
    with patch.object(chatty, "_redis_client", return_value=None):
        assert join().status_code == 200
    assert len(session.saved) == 1


def test_phone_is_optional_and_escaped_in_the_notice(page):
    join, session, send = page
    assert join(phone=" Galaxy <b>S24</b> ").status_code == 200
    assert session.phones["ana@example.com"] == "Galaxy <b>S24</b>"
    assert "&lt;b&gt;S24" in send.await_args.kwargs["body"]
    assert join("luis@example.com").status_code == 200
    assert session.phones["luis@example.com"] is None
    assert join("eva@example.com", phone="x" * 61).status_code == 422


def test_newsletter_only_if_asked(page):
    join, session, send = page
    assert join().status_code == 200
    assert session.newsletter == set()
    assert "Newsletter: no" in send.await_args.kwargs["body"]
    assert join("eva@example.com", newsletter=True).status_code == 200
    assert session.newsletter == {"eva@example.com"}
    assert "Newsletter: sí" in send.await_args.kwargs["body"]


def test_can_add_the_newsletter_later_and_an_empty_box_keeps_it(page):
    join, session, send = page
    join()
    assert join(newsletter=True).json() == {"status": "ok"}
    assert session.newsletter == {"ana@example.com"}
    join()
    assert session.newsletter == {"ana@example.com"}
    assert send.await_count == 1


def test_phone_question_after_signing_up(page):
    join, session, send = page
    url = "/api/v1/chatty/waitlist/phone"
    join()
    ask = lambda **body: join.client.post(url, json={"email": "Ana@example.com", **body})  # noqa: E731
    assert ask(platform="iphone").json() == {"status": "ok"}
    assert ask(wants_iphone=False).status_code == 200
    assert session.answers == {"ana@example.com": {"platform": "iphone", "wants_iphone": False}}
    assert ask(platform="android", phone=" Pixel 9 ").status_code == 200
    assert session.answers["ana@example.com"]["phone"] == "Pixel 9"
    assert ask(platform="nokia").status_code == 422
    # Same answer for an address that isn't on the list, and nothing gets created.
    assert join.client.post(url, json={"email": "x@example.com", "platform": "other"}).json() == {"status": "ok"}
    assert list(session.saved) == ["ana@example.com"]
    assert send.await_count == 1
    assert [ask(platform="android").status_code for _ in range(20)][-1] == 429


def test_iphone_interest_from_the_question_list(page):
    join, session, send = page
    assert join(wants_iphone=True).status_code == 200
    assert session.answers["ana@example.com"] == {"platform": "iphone", "wants_iphone": True}
    assert "iPhone" in send.await_args.kwargs["body"]
    join("eva@example.com")
    assert "eva@example.com" not in session.answers
    join("eva@example.com", wants_iphone=True)
    assert session.answers["eva@example.com"]["wants_iphone"] is True


def write(page, ip="1.1.1.1", **body):
    return page[0].client.post(
        "/api/v1/chatty/contact",
        json={"email": "ana@example.com", "topic": "delete", **body},
        headers={"cf-connecting-ip": ip},
    )


def test_contact_reaches_only_the_owner_and_is_escaped(page):
    _, session, send = page
    send.return_value = {"id": "1", "status": "sent"}
    assert write(page, message=" <b>hola</b> ").json() == {"status": "ok"}
    sent = send.await_args.kwargs
    assert sent["to_email"] != "ana@example.com"
    assert "borrar sus datos" in sent["body"]
    assert "&lt;b&gt;hola" in sent["body"]
    assert session.saved == {}


def test_contact_never_claims_success_if_the_notice_failed(page):
    send = page[2]
    send.side_effect = RuntimeError("quota")
    assert write(page).status_code == 503
    send.side_effect = None
    send.return_value = {"id": "mock", "status": "sent (dev mock)"}
    assert write(page).status_code == 503


def test_contact_rejects_bots_and_bad_input(page):
    send = page[2]
    send.return_value = {"id": "1", "status": "sent"}
    assert write(page, website="http://spam").status_code == 200
    send.assert_not_awaited()
    assert write(page, topic="sell").status_code == 422
    assert write(page, message="x" * 1001).status_code == 422
    assert write(page, topic="other", message="  ").status_code == 422


def test_contact_limits(page):
    send = page[2]
    send.return_value = {"id": "1", "status": "sent"}
    assert [write(page).status_code for _ in range(6)] == [200] * 5 + [429]
    codes = [write(page, ip=f"4.4.4.{i}").status_code for i in range(chatty.MESSAGES_PER_DAY)]
    assert codes[-1] == 503
    assert send.await_count == chatty.MESSAGES_PER_DAY
