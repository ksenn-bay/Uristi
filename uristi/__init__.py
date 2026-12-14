import os
from datetime import timedelta
from urllib.parse import urlsplit

from flask import Flask, jsonify, render_template, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from werkzeug.middleware.proxy_fix import ProxyFix

db = SQLAlchemy()
limiter = Limiter(get_remote_address)


def create_app(test_config=None) -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.getenv("SECRET_KEY"),
        DATABASE_URL=os.getenv("DATABASE_URL"),
        PUBLIC_URL=(os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "http://127.0.0.1:5000").rstrip("/"),
        MAIL_MODE=os.getenv("MAIL_MODE", "file"),
        MAIL_FROM=os.getenv("MAIL_FROM", "noreply@example.test"),
        RESEND_API_KEY=os.getenv("RESEND_API_KEY"),
        SMTP_HOST=os.getenv("SMTP_HOST"),
        SMTP_PORT=os.getenv("SMTP_PORT", "587"),
        SMTP_USER=os.getenv("SMTP_USER"),
        SMTP_PASSWORD=os.getenv("SMTP_PASSWORD"),
        RATELIMIT_STORAGE_URI=os.getenv("RATELIMIT_STORAGE_URI", "memory://"),
        PERMANENT_SESSION_LIFETIME=timedelta(days=7),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=16 * 1024,
        TRUSTED_PROXY_HOPS=os.getenv("TRUSTED_PROXY_HOPS", "0"),
    )
    if test_config:
        app.config.update(test_config)

    database_url = app.config["DATABASE_URL"]
    if not database_url or not app.config["SECRET_KEY"]:
        raise RuntimeError("Set DATABASE_URL and SECRET_KEY before starting Uristi.")
    for prefix in ("postgres://", "postgresql://"):
        if database_url.startswith(prefix):
            database_url = "postgresql+psycopg://" + database_url.removeprefix(prefix)
            break
    if not database_url.startswith("postgresql+psycopg://"):
        raise RuntimeError("DATABASE_URL must point to PostgreSQL.")

    public_url = urlsplit(app.config["PUBLIC_URL"])
    if (
        public_url.scheme not in {"http", "https"} or not public_url.hostname
        or public_url.username or public_url.password
        or public_url.path or public_url.query or public_url.fragment
    ):
        raise RuntimeError("PUBLIC_URL must be an HTTP(S) origin without a path.")
    if public_url.scheme != "https" and public_url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("Use HTTPS for a public deployment.")
    app.config["SESSION_COOKIE_SECURE"] = public_url.scheme == "https"
    if app.config["MAIL_MODE"] not in {"file", "smtp", "resend"}:
        raise RuntimeError("MAIL_MODE must be file, smtp, or resend.")
    if app.config["MAIL_MODE"] == "resend" and not app.config["RESEND_API_KEY"]:
        raise RuntimeError("Set RESEND_API_KEY for MAIL_MODE=resend.")
    if app.config["MAIL_MODE"] == "smtp" and not all(
        app.config[key] for key in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM")
    ):
        raise RuntimeError("Configure SMTP_HOST, SMTP_USER, SMTP_PASSWORD and MAIL_FROM.")

    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
    proxy_hops = int(app.config["TRUSTED_PROXY_HOPS"])
    if proxy_hops < 0:
        raise RuntimeError("TRUSTED_PROXY_HOPS must be non-negative.")
    if proxy_hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_hops)

    db.init_app(app)
    Migrate(app, db)
    limiter.init_app(app)

    from .auth import auth

    app.register_blueprint(auth)

    @app.get("/")
    def home():
        return render_template("index.html", file_mail=app.config["MAIL_MODE"] == "file")

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.before_request
    def check_origin():
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if origin is not None and origin != app.config["PUBLIC_URL"]:
                return jsonify(error="invalid_origin"), 403

    @app.after_request
    def prevent_caching(response):
        if request.path.startswith("/api/") or request.path == "/verify-email":
            response.headers["Cache-Control"] = "no-store"
        if request.path in {"/verify-email", "/api/email/verify"}:
            response.headers["Referrer-Policy"] = "origin"
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
            )
        return response

    @app.errorhandler(429)
    def rate_limited(error):
        response = error.get_response()
        response.set_data(app.json.dumps({"error": "rate_limited"}))
        response.mimetype = "application/json"
        return response

    return app
