"""Free, zero-cost multi-layer email deliverability verifier (DNS + SMTP RCPT TO)."""

from __future__ import annotations

import smtplib
import socket
from dataclasses import dataclass

import dns.exception
import dns.resolver

from oxflow_os.config import BLOCKED_DOMAINS, BLOCKED_EMAIL_PREFIXES, SETTINGS

DISPOSABLE_DOMAINS = {
    "mailinator.com",
    "tempmail.com",
    "temp-mail.org",
    "guerrillamail.com",
    "10minutemail.com",
    "yopmail.com",
    "trashmail.com",
    "sharklasers.com",
    "getnada.com",
    "dispostable.com",
}

BAD_MX_HOSTS = {"", ".", "localhost", "0.0.0.0"}


@dataclass
class VerificationResult:
    email: str
    deliverable: bool
    status: str  # deliverable | catch_all | undeliverable | invalid_syntax | no_mx | temp_unavailable
    mx_valid: bool
    mx_hosts: list[str]
    smtp_code: int | None
    detail: str


def _valid_syntax(email: str) -> bool:
    if not email or "@" not in email or " " in email:
        return False
    local, dom = email.rsplit("@", 1)
    if not local or not dom or "." not in dom:
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    if len(email) > 254 or len(local) > 64:
        return False
    if any(dom.endswith(f".{ext}") for ext in ("png", "jpg", "jpeg", "svg", "webp", "gif", "css", "js", "woff2")):
        return False
    if local in BLOCKED_EMAIL_PREFIXES or any(local.startswith(p + "+") for p in BLOCKED_EMAIL_PREFIXES):
        return False
    if any(marker in local for marker in ("career", "jobs", "recruit", "hiring", "talent", "noreply", "donotreply")):
        return False
    if dom in DISPOSABLE_DOMAINS or dom in BLOCKED_DOMAINS:
        return False
    if dom.endswith(".gov") or dom.endswith(".edu") or dom.endswith(".mil") or ".gov." in dom:
        return False
    return True


def resolve_mx_status(domain: str) -> tuple[list[str], bool, str]:
    """Return (sorted MX hosts, is_temp_dns_error, detail) for domain, filtering RFC 7505 Null-MX."""
    try:
        answers = dns.resolver.resolve(domain, "MX", lifetime=6.0)
        hosts = []
        for _pref, exch in sorted((r.preference, str(r.exchange).rstrip(".")) for r in answers):
            ex_l = exch.lower()
            if ex_l in BAD_MX_HOSTS:
                continue
            hosts.append(exch)
        if not hosts:
            return [], False, "No valid MX records found for domain"
        return hosts, False, ""
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.YXDOMAIN):
        return [], False, "No valid MX records found for domain"
    except (dns.resolver.LifetimeTimeout, dns.resolver.NoNameservers, dns.exception.Timeout, OSError) as exc:
        return [], True, f"Temporary DNS error resolving MX for {domain}: {exc}"
    except Exception as exc:
        return [], True, f"Transient DNS lookup error for {domain}: {exc}"


def resolve_mx(domain: str) -> list[str]:
    """Return sorted MX hosts for domain, filtering out RFC 7505 Null-MX."""
    hosts, _temp_err, _detail = resolve_mx_status(domain)
    return hosts


IP_POLICY_MARKERS = (
    "dynamic ip",
    "blacklisted",
    "block list",
    "spamhaus",
    "policy reasons",
    "client host",
    "sorbs",
    "barracuda",
    "rbl",
    "dnsbl",
)

HARD_BOUNCE_MARKERS = (
    "5.1.1",
    "does not exist",
    "no such user",
    "unknown user",
    "user unknown",
    "no mailbox",
    "mailbox not found",
    "mailbox unavailable",
    "recipient address rejected",
    "invalid recipient",
    "relay access denied",
    "relay not permitted",
)


def _smtp_rcpt_probe(mx_host: str, target_email: str, probe_domain: str) -> tuple[str, int | None, str]:
    """Perform SMTP RCPT TO verification without sending any email."""
    sender = SETTINGS.sender_email
    helo_domain = sender.split("@", 1)[1] if "@" in sender else "oxflow.studio"
    fake_email = f"oxflow_verify_9x7k2m@{probe_domain}"

    server: smtplib.SMTP | None = None
    try:
        server = smtplib.SMTP(mx_host, 25, timeout=10)
        server.ehlo_or_helo_if_needed()
        # Try opportunistic STARTTLS if supported (some MX servers require TLS before MAIL FROM)
        try:
            if server.has_extn("starttls"):
                server.starttls()
                server.ehlo()
        except Exception:
            pass

        code_mail, msg_mail = server.mail(sender)
        if code_mail >= 500:
            m_low = str(msg_mail).lower()
            if any(k in m_low for k in IP_POLICY_MARKERS):
                return "mx_ip_policy", code_mail, f"MX alive (residential IP probe blocked): {msg_mail!r}"
            return "temp_unavailable", code_mail, f"MAIL FROM rejected: {msg_mail!r}"

        # 1) Probe random nonexistent mailbox to detect catch-all servers
        catch_code, _ = server.rcpt(fake_email)
        is_catch_all = 200 <= catch_code < 300

        # 2) Probe the actual target address
        code, msg = server.rcpt(target_email)
        msg_str = msg.decode("utf-8", errors="ignore") if isinstance(msg, bytes) else str(msg)
        msg_low = msg_str.lower()

        if 200 <= code < 300:
            if is_catch_all:
                return "catch_all", code, f"Catch-all MX accepted probe + target ({code}): {msg_str[:160]}"
            return "deliverable", code, f"Verified mailbox ({code}): {msg_str[:160]}"

        if 500 <= code < 600:
            if any(k in msg_low for k in HARD_BOUNCE_MARKERS):
                return "undeliverable", code, f"Mailbox rejected ({code}): {msg_str[:180]}"
            if any(k in msg_low for k in IP_POLICY_MARKERS):
                return "mx_ip_policy", code, f"MX alive (residential IP probe blocked, Gmail/Workspace sends fine): {msg_str[:160]}"
            return "undeliverable", code, f"Mailbox rejected ({code}): {msg_str[:180]}"

        return "temp_unavailable", code, f"Temporary/greylist response ({code}): {msg_str[:160]}"
    except (smtplib.SMTPException, socket.timeout, OSError) as exc:
        return "temp_unavailable", None, f"SMTP probe error on {mx_host}: {exc}"
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                pass


def verify_email_deliverability(email: str, *, allow_catch_all: bool = True) -> VerificationResult:
    """Verify syntax, MX records, and live SMTP RCPT TO deliverability for free."""
    clean = (email or "").strip().lower()
    if not _valid_syntax(clean):
        return VerificationResult(
            email=clean,
            deliverable=False,
            status="invalid_syntax",
            mx_valid=False,
            mx_hosts=[],
            smtp_code=None,
            detail="Invalid syntax, blocked role prefix, or disposable/blocked domain",
        )

    domain = clean.split("@", 1)[1]
    mx_hosts, dns_temp_err, dns_detail = resolve_mx_status(domain)
    if not mx_hosts:
        if dns_temp_err:
            return VerificationResult(
                email=clean,
                deliverable=False,
                status="temp_unavailable",
                mx_valid=False,
                mx_hosts=[],
                smtp_code=None,
                detail=dns_detail[:300],
            )
        return VerificationResult(
            email=clean,
            deliverable=False,
            status="no_mx",
            mx_valid=False,
            mx_hosts=[],
            smtp_code=None,
            detail="No valid MX records found for domain",
        )

    last_status = "temp_unavailable"
    last_code: int | None = None
    last_detail = ""
    for mx in mx_hosts[:2]:
        status, code, detail = _smtp_rcpt_probe(mx, clean, domain)
        last_status, last_code, last_detail = status, code, detail
        if status in ("deliverable", "undeliverable", "catch_all", "mx_ip_policy"):
            break

    if last_status == "deliverable":
        ok = True
    elif last_status in ("catch_all", "mx_ip_policy"):
        ok = allow_catch_all
    elif last_status == "temp_unavailable":
        # Do NOT mark deliverable on unknown if strict, but allow MX-backed fallback only when MX is Google/M365?
        # Wait: user asked "make sure the email delivers if not then reject that mail from the list".
        # So if SMTP explicitly returned 5xx -> REJECT. If port 25 timed out / greylisted, try again later before sending!
        ok = False
    else:
        ok = False

    return VerificationResult(
        email=clean,
        deliverable=ok,
        status=last_status,
        mx_valid=True,
        mx_hosts=mx_hosts[:5],
        smtp_code=last_code,
        detail=last_detail,
    )
