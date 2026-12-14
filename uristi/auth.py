import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from email_validator import EmailNotValidError, validate_email
from flask import Blueprint, current_app, render_template, request, session
from sqlalchemy.dialects.postgresql import insert
from werkzeug.security import check_password_hash, generate_password_hash

from . import db, limiter
from .mail import send_verification_email
from .models import EmailVerificationToken, User

auth = Blueprint("auth", __name__)
DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_hex(32))


def json_body():
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def normalized_email(value):
    if not isinstance(value, str) or len(value) > 254:
        return None
    try:
        # SMTP delivery proves ownership. Domain policy is independent of provider.
        return validate_email(
            value.strip().casefold(), check_deliverability=False, allow_smtputf8=False
        ).ascii_email
    except EmailNotValidError:
        return None


def valid_password(password, minimum=1):
    if not isinstance(password, str) or not minimum <= len(password) <= 128:
        return False
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def eligible_token(token):
    return isinstance(token, str) and len(token) == 43 and token.isascii()


def issue_token(user_id, now):
    token = secrets.token_urlsafe(32)
    values = {
        "token_hash": token_hash(token),
        "issued_at": now,
        "expires_at": now + timedelta(hours=24),
        "used_at": None,
    }
    statement = insert(EmailVerificationToken).values(user_id=user_id, **values)
    db.session.execute(
        statement.on_conflict_do_update(index_elements=["user_id"], set_=values)
    )
    db.session.commit()
    return token


def deliver_token(email, token):
    try:
        send_verification_email(email, token)
    except OSError as error:
        # SMTP errors can contain recipient addresses and server responses.
        current_app.logger.warning("Verification email delivery failed (%s)", type(error).__name__)


@auth.post("/api/register")
@limiter.limit("10 per minute")
def register():
    body = json_body()
    email = normalized_email(body.get("email"))
    password = body.get("password")
    if email is None or not valid_password(password, minimum=12):
        return {"error": "invalid_registration"}, 400

    statement = insert(User).values(email=email, password_hash=generate_password_hash(password))
    user_id = db.session.execute(
        statement.on_conflict_do_nothing(index_elements=["email"]).returning(User.id)
    ).scalar_one_or_none()
    if user_id is not None:
        token = issue_token(user_id, datetime.now(timezone.utc))
        deliver_token(email, token)
    else:
        db.session.rollback()
    return {"status": "accepted"}, 202


@auth.post("/api/email/resend")
@limiter.limit("5 per minute")
def resend():
    email = normalized_email(json_body().get("email"))
    if email is None:
        return {"error": "invalid_email"}, 400

    user = db.session.scalar(db.select(User).filter_by(email=email).with_for_update())
    if user is not None and user.email_verified_at is None:
        previous_token = db.session.get(EmailVerificationToken, user.id)
        now = datetime.now(timezone.utc)
        if previous_token is None or previous_token.issued_at <= now - timedelta(seconds=60):
            token = issue_token(user.id, now)
            deliver_token(email, token)
    return {"status": "accepted"}, 202


@auth.get("/verify-email")
def verification_page():
    token = request.args.get("token")
    return render_template("verify_email.html", token=token if eligible_token(token) else None)


@auth.post("/api/email/verify")
@limiter.limit("10 per minute")
def verify():
    is_form = request.mimetype == "application/x-www-form-urlencoded"
    fields = request.form if is_form else json_body()
    token = fields.get("token")
    password = fields.get("password")
    error = verify_account(token, password)
    if is_form:
        return render_template(
            "verify_email.html", token=token if eligible_token(token) else None,
            result=error or "verified",
        ), 400 if error else 200
    if error:
        return {"error": error}, 400
    return "", 204


def verify_account(token, password):
    if not eligible_token(token) or not valid_password(password):
        return "invalid_verification"

    digest = token_hash(token)
    user_id = db.session.scalar(
        db.select(EmailVerificationToken.user_id).filter_by(token_hash=digest)
    )
    if user_id is None:
        return "invalid_verification"

    # Use the same lock order as resend so a rotated token cannot be accepted.
    user = db.session.get(User, user_id, with_for_update=True)
    record = db.session.get(EmailVerificationToken, user_id)
    now = datetime.now(timezone.utc)
    if (
        user is None or user.email_verified_at is not None or record is None
        or record.token_hash != digest or record.used_at is not None or record.expires_at <= now
        or not check_password_hash(user.password_hash, password)
    ):
        return "invalid_verification"

    user.email_verified_at = now
    record.used_at = now
    db.session.commit()
    return None


@auth.post("/api/login")
@limiter.limit("10 per minute")
def login():
    body = json_body()
    email = normalized_email(body.get("email"))
    password = body.get("password")
    if email is None or not valid_password(password):
        return {"error": "invalid_credentials"}, 401

    user = db.session.scalar(db.select(User).filter_by(email=email))
    password_hash = user.password_hash if user else DUMMY_PASSWORD_HASH
    if not check_password_hash(password_hash, password) or user is None:
        return {"error": "invalid_credentials"}, 401
    if user.email_verified_at is None:
        return {"error": "email_not_verified"}, 403

    session.clear()
    session.permanent = True
    session["user_id"] = user.id
    return {"id": user.id, "email": user.email}


@auth.get("/api/me")
def me():
    user_id = session.get("user_id")
    user = db.session.get(User, user_id) if user_id is not None else None
    if user is None or user.email_verified_at is None:
        session.clear()
        return {"error": "authentication_required"}, 401
    return {"id": user.id, "email": user.email}


@auth.post("/api/logout")
def logout():
    if not request.is_json:
        return {"error": "json_required"}, 415
    session.clear()
    return "", 204
