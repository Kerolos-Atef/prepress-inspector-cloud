"""Outgoing e-mail: sign-up confirmation and password-reset links.

Backends (picked from the environment, see config.py):
  resend   HTTPS API - set RESEND_API_KEY
  brevo    HTTPS API - set BREVO_API_KEY
  smtp     any SMTP server - set PPI_SMTP_HOST / PORT / USER / PASSWORD
  console  nothing configured: the message is written to the server log
  memory   used by the tests: messages are collected in `outbox`
"""
import json
import logging
import smtplib
import ssl
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from html import escape

from . import config

log = logging.getLogger("ppi.mail")
outbox = []     # memory backend only: [{"to", "subject", "text", "html"}]


def backend() -> str:
    if config.MAIL_BACKEND:
        return config.MAIL_BACKEND
    if config.RESEND_API_KEY:
        return "resend"
    if config.BREVO_API_KEY:
        return "brevo"
    if config.SMTP_HOST:
        return "smtp"
    return "console"


def configured() -> bool:
    """True when messages really leave the server."""
    return backend() in ("resend", "brevo", "smtp")


def _sender():
    name, addr = parseaddr(config.MAIL_FROM)
    return name or config.APP_NAME, addr or config.SMTP_USER or "no-reply@localhost"


def _post_json(url: str, headers: dict, payload: dict):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "User-Agent": "prepress-inspector/1.0", **headers})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}") from None


def send(to: str, subject: str, text: str, html: str) -> bool:
    """Send one message. Never raises: failures are logged and reported as False."""
    kind = backend()
    name, addr = _sender()
    try:
        if kind == "memory":
            outbox.append({"to": to, "subject": subject, "text": text, "html": html})
        elif kind == "resend":
            _post_json("https://api.resend.com/emails",
                       {"Authorization": f"Bearer {config.RESEND_API_KEY}"},
                       {"from": formataddr((name, addr)), "to": [to], "subject": subject,
                        "text": text, "html": html})
        elif kind == "brevo":
            _post_json("https://api.brevo.com/v3/smtp/email", {"api-key": config.BREVO_API_KEY},
                       {"sender": {"name": name, "email": addr}, "to": [{"email": to}],
                        "subject": subject, "textContent": text, "htmlContent": html})
        elif kind == "smtp":
            msg = EmailMessage()
            msg["From"], msg["To"], msg["Subject"] = formataddr((name, addr)), to, subject
            msg.set_content(text)
            msg.add_alternative(html, subtype="html")
            ctx = ssl.create_default_context()
            if config.SMTP_PORT == 465:
                server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=15, context=ctx)
            else:
                server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
            with server:
                server.ehlo()
                if config.SMTP_PORT != 465 and server.has_extn("starttls"):
                    server.starttls(context=ctx)
                    server.ehlo()
                if config.SMTP_USER:
                    server.login(config.SMTP_USER, config.SMTP_PASSWORD)
                server.send_message(msg)
        else:
            print("\n" + "=" * 64 + "\n  E-MAIL NOT SENT - no mail service is configured (see README)."
                  f"\n  to:      {to}\n  subject: {subject}\n\n{text}\n" + "=" * 64 + "\n", flush=True)
        return True
    except Exception as e:      # a mail outage must never break sign-up or reset requests
        log.error("Could not send e-mail to %s via %s: %s", to, kind, e)
        return False


def _render(heading: str, intro: str, button: str, link: str, footer: str):
    app = config.APP_NAME
    text = f"{heading}\n\n{intro}\n\n{button}:\n{link}\n\n{footer}\n\n{app}"
    html = f"""<!doctype html><html><body style="margin:0;padding:24px;background:#f3f4f6;font-family:Arial,Helvetica,sans-serif;color:#111827">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">
<table role="presentation" width="520" cellpadding="0" cellspacing="0" style="max-width:520px;background:#ffffff;border-radius:10px;padding:32px">
<tr><td>
<p style="margin:0 0 20px;font-size:13px;color:#6b7280">{escape(app)}</p>
<h1 style="margin:0 0 12px;font-size:20px">{escape(heading)}</h1>
<p style="margin:0 0 24px;font-size:15px;line-height:1.5">{escape(intro)}</p>
<p style="margin:0 0 24px"><a href="{escape(link)}" style="display:inline-block;background:#2563eb;color:#ffffff;text-decoration:none;font-weight:bold;padding:12px 22px;border-radius:8px">{escape(button)}</a></p>
<p style="margin:0 0 8px;font-size:13px;color:#6b7280">If the button does not work, copy this address into your browser:</p>
<p style="margin:0 0 24px;font-size:13px;word-break:break-all"><a href="{escape(link)}" style="color:#2563eb">{escape(link)}</a></p>
<p style="margin:0;font-size:13px;color:#6b7280;line-height:1.5">{escape(footer)}</p>
</td></tr></table></td></tr></table></body></html>"""
    return text, html


def _hours(n: int) -> str:
    return f"{n} hour" + ("" if n == 1 else "s")


def send_verification(to: str, name: str, link: str) -> bool:
    text, html = _render(
        "Confirm your email address",
        f"Hi {name}, thanks for signing up. Confirm this address to activate your account.",
        "Confirm email", link,
        f"The link works once and expires in {_hours(config.VERIFY_LINK_HOURS)}. "
        "If you did not create this account, ignore this message - nothing will happen.")
    return send(to, f"Confirm your email - {config.APP_NAME}", text, html)


def send_reset(to: str, name: str, link: str) -> bool:
    mins = config.RESET_LINK_MINUTES
    life = _hours(mins // 60) if mins % 60 == 0 else f"{mins} minutes"
    text, html = _render(
        "Reset your password",
        f"Hi {name}, we received a request to reset the password for this account.",
        "Choose a new password", link,
        f"The link works once and expires in {life}. If you did not ask for this, "
        "ignore this message - your password stays the same.")
    return send(to, f"Reset your password - {config.APP_NAME}", text, html)
