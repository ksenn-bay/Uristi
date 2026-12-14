import os
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from flask_migrate import upgrade
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from uristi import create_app, db
from uristi.models import EmailVerificationToken, User

PASSWORD = "a longer test password"
EMAIL = "user@mail.ru"


@pytest.fixture
def app(tmp_path):
    database_url = os.getenv("TEST_DATABASE_URL")
    if not database_url:
        pytest.fail("Set TEST_DATABASE_URL to a PostgreSQL test database (see README).")

    url = make_url(database_url).set(drivername="postgresql+psycopg")
    schema = f"test_{uuid4().hex}"
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    config = {
        "DATABASE_URL": url.update_query_dict({"options": f"-csearch_path={schema}"})
        .render_as_string(hide_password=False),
        "SECRET_KEY": "test-key-not-for-deployment",
        "MAIL_MODE": "file",
        "MAIL_OUTBOX": tmp_path,
        "TESTING": True,
    }
    app = create_app(config)
    try:
        with app.app_context():
            upgrade()
        yield app, config
    finally:
        with app.app_context():
            db.engine.dispose()
        with engine.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()


def read_link(outbox):
    latest = max(outbox.glob("*.eml"), key=lambda file: file.stat().st_mtime_ns)
    message = BytesParser(policy=policy.default).parsebytes(latest.read_bytes())
    link = next(line for line in message.get_content().splitlines() if line.startswith("http"))
    parsed = urlsplit(link)
    return f"{parsed.path}?{parsed.query}", parse_qs(parsed.query)["token"][0]


def test_registration_confirmation_and_login_after_restart(app):
    server, config = app
    client = server.test_client()
    credentials = {"email": EMAIL, "password": PASSWORD}
    assert client.get("/api/health").json == {"status": "ok"}
    assert client.get("/api/me").status_code == 401
    assert client.post("/api/register", json=credentials).status_code == 202
    duplicate = client.post("/api/register", json={
        "email": EMAIL.upper(), "password": "another valid password",
    })
    assert duplicate.json == {"status": "accepted"}
    assert len(list(config["MAIL_OUTBOX"].glob("*.eml"))) == 1
    assert client.post("/api/login", json=credentials).status_code == 403
    link, token = read_link(config["MAIL_OUTBOX"])
    assert "Подтвердить почту" in client.get(link).get_data(as_text=True)
    assert client.post("/api/login", json=credentials).status_code == 403
    assert client.post("/api/email/verify", json={"token": token, "password": "wrong"}).status_code == 400
    confirmed = client.post(
        "/api/email/verify", data={"token": token, "password": PASSWORD},
        headers={"Origin": "http://127.0.0.1:5000"},
    )
    assert confirmed.status_code == 200
    assert "Почта подтверждена" in confirmed.get_data(as_text=True)
    assert client.post("/api/email/verify", json={"token": token, "password": PASSWORD}).status_code == 400

    with server.app_context():
        user = db.session.execute(db.select(User)).scalar_one()
        assert user.password_hash.startswith("scrypt:")
        assert PASSWORD not in user.password_hash
        record = db.session.get(EmailVerificationToken, user.id)
        assert record.token_hash != token
        assert record.used_at is not None

    with create_app(config).test_client() as restarted:
        login = restarted.post("/api/login", json=credentials)
        assert login.status_code == 200
        assert "HttpOnly" in login.headers["Set-Cookie"]
        assert "SameSite=Lax" in login.headers["Set-Cookie"]
        assert restarted.get("/api/me").json == login.json
        assert restarted.post("/api/logout", json={}).status_code == 204
        assert restarted.get("/api/me").status_code == 401


def test_expiry_resend_and_rate_limits(app):
    server, config = app
    client = server.test_client()
    email = "user@example.com"
    assert client.post("/api/register", json={"email": email, "password": PASSWORD}).status_code == 202
    _, old_token = read_link(config["MAIL_OUTBOX"])
    assert client.post("/api/email/resend", json={"email": email}).status_code == 202
    assert len(list(config["MAIL_OUTBOX"].glob("*.eml"))) == 1

    with server.app_context():
        record = db.session.execute(db.select(EmailVerificationToken)).scalar_one()
        record.issued_at = datetime.now(timezone.utc) - timedelta(hours=25)
        record.expires_at = record.issued_at + timedelta(hours=24)
        db.session.commit()

    assert client.post("/api/email/verify", json={"token": old_token, "password": PASSWORD}).status_code == 400
    assert client.post("/api/email/resend", json={"email": email}).status_code == 202
    _, new_token = read_link(config["MAIL_OUTBOX"])
    assert new_token != old_token
    assert client.post("/api/email/verify", json={"token": old_token, "password": PASSWORD}).status_code == 400
    assert client.post("/api/email/verify", json={"token": new_token, "password": PASSWORD}).status_code == 204
    for _ in range(3):
        assert client.post("/api/email/resend", json={"email": email}).status_code == 202
    assert client.post("/api/email/resend", json={"email": email}).json == {"error": "rate_limited"}


def test_malformed_requests_and_cross_origin_posts(app):
    server, _ = app
    client = server.test_client()
    assert client.post("/api/register", json=["invalid"]).status_code == 400
    assert client.post("/api/register", json={"email": EMAIL, "password": "short"}).status_code == 400
    assert client.post("/api/login", json={"email": EMAIL, "password": PASSWORD}).status_code == 401
    rejected = client.post("/api/login", json={}, headers={"Origin": "https://example.com"})
    assert rejected.json == {"error": "invalid_origin"}
    assert client.post("/api/logout").status_code == 415


def test_delivery_failure_preserves_pending_account_and_allows_retry(app, monkeypatch):
    server, config = app
    client = server.test_client()
    credentials = {"email": EMAIL, "password": PASSWORD}

    def unavailable(recipient, token):
        raise OSError("mail service unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("uristi.auth.send_verification_email", unavailable)
        assert client.post("/api/register", json=credentials).status_code == 202

    assert client.post("/api/login", json=credentials).status_code == 403
    assert not list(config["MAIL_OUTBOX"].glob("*.eml"))
    with server.app_context():
        record = db.session.execute(db.select(EmailVerificationToken)).scalar_one()
        record.issued_at -= timedelta(minutes=2)
        db.session.commit()

    assert client.post("/api/email/resend", json={"email": EMAIL}).status_code == 202
    _, token = read_link(config["MAIL_OUTBOX"])
    assert client.post(
        "/api/email/verify", json={"token": token, "password": PASSWORD}
    ).status_code == 204
    assert client.post("/api/login", json=credentials).status_code == 200


def test_resend_email_payload(app, monkeypatch):
    from json import loads
    from unittest.mock import MagicMock

    from uristi.mail import send_verification_email

    server, _ = app
    server.config.update(
        MAIL_MODE="resend",
        MAIL_FROM="Uristi <notify@example.com>",
        RESEND_API_KEY="test-key",
        PUBLIC_URL="https://uristi.example.com",
    )
    send_request = MagicMock()
    monkeypatch.setattr("uristi.mail.urlopen", send_request)

    with server.app_context():
        send_verification_email(EMAIL, "test-token")

    request = send_request.call_args.args[0]
    payload = loads(request.data)
    assert request.full_url == "https://api.resend.com/emails"
    assert request.method == "POST"
    assert payload["to"] == [EMAIL]
    assert payload["from"] == "Uristi <notify@example.com>"
    assert "https://uristi.example.com/verify-email?token=test-token" in payload["text"]
