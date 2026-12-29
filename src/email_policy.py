"""Decides whether an email found on the web may be saved as a company's contact.

An email is kept only if it belongs to the company's own domain (or a known alias),
is not free mail or a placeholder, and its domain can receive mail (MX record).
An MX record does not prove the mailbox exists, so passing here never means verified.
"""

from __future__ import annotations

import logging
import re

import dns.asyncresolver
import dns.exception
import dns.resolver

logger = logging.getLogger(__name__)

MX_LOOKUP_SECONDS = 4.0

FREE_MAIL_DOMAINS = {
    "aol.com", "gmail.com", "gmx.com", "googlemail.com", "hotmail.co.in", "hotmail.co.uk",
    "hotmail.com", "icloud.com", "live.com", "live.in", "mail.com", "me.com", "msn.com",
    "outlook.com", "outlook.in", "proton.me", "protonmail.com", "rediff.com",
    "rediffmail.com", "yahoo.co", "yahoo.co.in", "yahoo.co.uk", "yahoo.com", "yahoo.in",
    "yandex.com", "ymail.com", "zohomail.com", "zohomail.in",
}
PLACEHOLDER_DOMAINS = {"example.com", "example.net", "example.org", "test.com", "domain.com"}

# Other domains a company is known to send mail from: {"acme.com": {"acme.in"}}.
# Add an entry only after checking that both domains belong to the same company.
DOMAIN_ALIASES: dict[str, set[str]] = {}

SITE_SECTIONS = {"blog", "career", "careers", "hiring", "hr", "jobs", "www"}
# Second-level labels of country suffixes such as co.in and com.au.
SUFFIX_LABELS = {"ac", "co", "com", "edu", "firm", "gen", "gov", "net", "org"}


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].strip().lower()


def main_domain(host: str) -> str:
    """careers.acme.com -> acme.com. Leaves names such as careers.co.in alone."""
    section, _, rest = host.partition(".")
    if section not in SITE_SECTIONS or "." not in rest or rest.split(".")[0] in SUFFIX_LABELS:
        return host
    return rest


def name_fits_domain(name: str | None, domain: str) -> bool:
    """True when the site's own name appears in the company name, or the other way round."""
    compact_name = re.sub(r"[^a-z0-9]", "", (name or "").lower())
    site = re.sub(r"[^a-z0-9]", "", main_domain(domain).split(".")[0])
    if not compact_name:
        return False
    # Two-letter sites such as in.example.com would match almost any name.
    return compact_name in site or (len(site) > 2 and site in compact_name)


def belongs_to(domain: str, company_domain: str) -> bool:
    """True for the company's domain, one of its subdomains, or a known alias."""
    company_domain = main_domain(company_domain)
    allowed = {company_domain, *DOMAIN_ALIASES.get(company_domain, set())}
    return any(domain == d or domain.endswith("." + d) for d in allowed)


def rejection_reason(email: str, company_domain: str | None, mx: bool | None) -> str | None:
    """Why this email must be quarantined, or None if it may be saved.

    mx is the has_mx() result for the email's domain.
    """
    domain = email_domain(email)
    if domain in PLACEHOLDER_DOMAINS:
        return "placeholder_domain"
    if domain in FREE_MAIL_DOMAINS:
        return "free_mail"
    if not company_domain:
        return "company_domain_unknown"
    if not belongs_to(domain, company_domain):
        return "foreign_domain"
    if mx is None:
        return "mx_lookup_failed"
    return None if mx else "no_mx_record"


async def has_mx(domain: str) -> bool | None:
    """Whether the domain accepts mail, or None if DNS could not answer."""
    try:
        answer = await dns.asyncresolver.resolve(domain, "MX", lifetime=MX_LOOKUP_SECONDS)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return False
    except (dns.exception.DNSException, OSError, UnicodeError) as exc:
        logger.warning("MX lookup failed for %s: %s", domain, type(exc).__name__)
        return None
    # A single "." record (RFC 7505) means the domain does not accept mail.
    return any(str(record.exchange) != "." for record in answer)
