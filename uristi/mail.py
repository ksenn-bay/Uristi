import smtplib
import ssl
import tempfile
from email.message import EmailMessage
from email.policy import SMTP
from pathlib import Path
from urllib.parse import urlencode

from flask import current_app


def send_verification_email(recipient: str, token: str) -> None:
    config = current_app.config
    query = urlencode({"token": token})
    link = f"{config['PUBLIC_URL']}/verify-email?{query}"
    message = EmailMessage(policy=SMTP)
    message["From"] = config["MAIL_FROM"]
    message["To"] = recipient
    message["Subject"] = "Подтвердите почту для Uristi"
    message.set_content(
        f"Откройте ссылку и подтвердите почту для Uristi:\n\n{link}\n\n"
        "Ссылка действует 24 часа. Если вы не регистрировались, игнорируйте это письмо."
    )

    if config["MAIL_MODE"] == "file":
        outbox = Path(config.get("MAIL_OUTBOX", Path(current_app.instance_path) / "outbox"))
        outbox.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=outbox, suffix=".eml", delete=False) as mail_file:
            mail_file.write(message.as_bytes())
        return

    port = int(config["SMTP_PORT"])
    tls = ssl.create_default_context()
    if port == 465:
        connection = smtplib.SMTP_SSL(config["SMTP_HOST"], port, timeout=10, context=tls)
    else:
        connection = smtplib.SMTP(config["SMTP_HOST"], port, timeout=10)
    with connection as smtp:
        if port != 465:
            smtp.starttls(context=tls)
        smtp.login(config["SMTP_USER"], config["SMTP_PASSWORD"])
        smtp.send_message(message)
