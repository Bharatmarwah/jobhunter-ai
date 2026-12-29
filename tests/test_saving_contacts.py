"""What the repository saves, and what it sends to quarantine instead."""

import asyncio
import hashlib

import dns.asyncresolver
import dns.rdata
import dns.resolver
import pytest

from src import email_policy


def found(email, **extra):
    return {
        "company_name": "Acme",
        "normalized_domain": "acme.com",
        "email": email,
        "source": "web_tavily",
        "source_url": "https://blog.example.net/post",
        **extra,
    }


def saved_emails(db):
    return [r["email"] for r in db.execute("SELECT email FROM contacts ORDER BY id")]


async def test_foreign_domain_email_cannot_attach_to_a_company(repo, db, add_company):
    add_company("Acme", "acme.com")

    saved = await repo.upsert_discovered_records([found("someone@unrelated-firm.com")])

    assert saved == []
    assert saved_emails(db) == []


def quarantine(db):
    return db.execute("SELECT * FROM import_quarantine ORDER BY id").fetchall()


async def test_email_on_the_company_domain_or_a_subdomain_is_saved(repo, db, add_company):
    cid = add_company("Acme", "acme.com")

    saved = await repo.upsert_discovered_records([found("hr@acme.com"), found("jobs@mail.acme.com")])

    assert [(s["company_id"], s["email"]) for s in saved] == [
        (cid, "hr@acme.com"),
        (cid, "jobs@mail.acme.com"),
    ]
    assert quarantine(db) == []


async def test_lookalike_domain_is_foreign(repo, db, add_company):
    add_company("Acme", "acme.com")

    await repo.upsert_discovered_records([found("hr@notacme.com"), found("hr@acme.com.evil.net")])

    assert saved_emails(db) == []


async def test_known_alias_domain_is_saved(repo, db, add_company, monkeypatch):
    monkeypatch.setitem(email_policy.DOMAIN_ALIASES, "acme.com", {"acme.in"})
    add_company("Acme", "acme.com")

    await repo.upsert_discovered_records([found("hr@acme.in")])

    assert saved_emails(db) == ["hr@acme.in"]


async def test_rejected_email_goes_to_quarantine_with_its_page_and_reason(repo, db, add_company):
    cid = add_company("Acme", "acme.com")

    await repo.upsert_discovered_records([found("someone@unrelated-firm.com")])

    [row] = quarantine(db)
    assert row["source_file"] == "https://blog.example.net/post"
    assert row["row_number"] == 0
    assert row["reason"].startswith("foreign_domain:")
    assert row["raw_payload"]["email"] == "someone@unrelated-firm.com"
    assert row["raw_payload"]["company_id"] == cid


async def test_every_reject_from_one_page_is_kept_and_repeats_add_nothing(repo, db, add_company):
    add_company("Acme", "acme.com")
    rejects = [found("a@unrelated-firm.com"), found("b@unrelated-firm.com")]

    await repo.upsert_discovered_records(rejects)
    await repo.upsert_discovered_records(rejects)

    assert [r["raw_payload"]["email"] for r in quarantine(db)] == [
        "a@unrelated-firm.com",
        "b@unrelated-firm.com",
    ]


async def test_very_long_page_url_can_be_quarantined(repo, db, add_company):
    add_company("Acme", "acme.com")
    url = "https://blog.example.net/?q=" + "".join(str(i) for i in range(3000))

    await repo.upsert_discovered_records([found("a@unrelated-firm.com", source_url=url)])

    assert quarantine(db)[0]["raw_payload"]["source_url"] == url


@pytest.mark.parametrize(
    ("email", "reason"),
    [
        ("acme.hr@gmail.com", "free_mail"),
        ("hr@yahoo.in", "free_mail"),
        ("you@example.com", "placeholder_domain"),
        ("hr@dead.acme.com", "no_mx_record"),
        ("hr@slow.acme.com", "mx_lookup_failed"),
    ],
)
async def test_unusable_addresses_are_quarantined(repo, db, add_company, mx, email, reason):
    mx.update({"dead.acme.com": False, "slow.acme.com": None})
    add_company("Acme", "acme.com")

    await repo.upsert_discovered_records([found(email)])

    assert saved_emails(db) == []
    assert quarantine(db)[0]["reason"].split(":")[0] == reason


async def test_company_domain_is_never_taken_from_the_email_or_the_page(repo, db):
    await repo.upsert_discovered_records(
        [found("hr@acme.com", normalized_domain=None, website="https://acme.com/blog")]
    )

    assert db.execute("SELECT count(*) AS n FROM companies").fetchone()["n"] == 0
    assert quarantine(db)[0]["reason"].startswith("company_domain_unknown:")


async def test_stored_domain_beats_the_domain_in_the_record(repo, db, add_company):
    cid = add_company("Acme", "acme.com")

    await repo.upsert_discovered_records(
        [found("x@other.com", company_id=cid, normalized_domain="other.com")]
    )

    assert saved_emails(db) == []


async def test_same_name_on_another_domain_is_a_new_company_only_if_the_user_says_so(
    repo, db, add_company
):
    cid = add_company("Acme", "acme.com")
    record = found("press@directory.net", normalized_domain="directory.net")

    assert await repo.upsert_discovered_records([record]) == []
    assert quarantine(db)[0]["reason"].startswith("foreign_domain:")

    [saved] = await repo.upsert_discovered_records([{**record, "domain_confirmed": True}])
    assert saved["company_id"] != cid


async def test_domain_named_by_the_user_fills_an_empty_company_domain(repo, db, add_company):
    cid = add_company("Acme")

    await repo.upsert_discovered_records([found("hr@acme.com")])
    assert saved_emails(db) == []

    await repo.upsert_discovered_records([found("hr@acme.com", domain_confirmed=True)])
    assert saved_emails(db) == ["hr@acme.com"]
    row = db.execute("SELECT normalized_domain FROM companies WHERE id = %s", (cid,)).fetchone()
    assert row["normalized_domain"] == "acme.com"


async def test_suppressed_email_is_neither_saved_nor_quarantined(repo, db, add_company):
    add_company("Acme", "acme.com")
    await repo.suppress_email("hr@acme.com")

    assert await repo.upsert_discovered_records([found("hr@acme.com")]) == []
    assert saved_emails(db) == [] and quarantine(db) == []


async def test_finding_a_contact_again_fills_gaps_but_never_overwrites(repo, db, add_company):
    add_company("Acme", "acme.com", ["hr@acme.com"])
    db.execute("UPDATE contacts SET full_name = 'From CSV', last_checked_at = '2020-01-01'")

    await repo.upsert_discovered_records(
        [found("hr@acme.com", full_name="From web", title="Recruiter", confidence=0.95)]
    )

    row = db.execute("SELECT *, last_checked_at > now() - interval '1 day' AS checked FROM contacts").fetchone()
    assert (row["full_name"], row["title"], float(row["confidence"])) == ("From CSV", "Recruiter", 0.5)
    assert row["checked"]


@pytest.mark.parametrize(
    ("dns_reply", "expected"),
    [
        (["10 mail.acme.com."], True),
        (["0 ."], False),
        (dns.resolver.NXDOMAIN(), False),
        (dns.resolver.NoAnswer(), False),
        (dns.resolver.LifetimeTimeout(timeout=4, errors=[]), None),
    ],
)
async def test_mx_lookup(monkeypatch, dns_reply, expected):
    async def resolve(domain, kind, lifetime):
        if isinstance(dns_reply, Exception):
            raise dns_reply
        return [dns.rdata.from_text("IN", "MX", record) for record in dns_reply]

    monkeypatch.setattr(dns.asyncresolver, "resolve", resolve)

    assert await email_policy.has_mx("acme.com") is expected


@pytest.mark.parametrize(
    "bad",
    [
        {"title": "Recruiter\x00"},
        {"full_name": "Broken \ud800 name"},
        {"email": "".join(hashlib.sha256(str(i).encode()).hexdigest() for i in range(120)) + "@acme.com"},
        {"email": "a@unrelated-firm.com", "source_url": "https://e.net/" + "".join(chr(0x1F300 + i % 700) for i in range(1000))},
        {"email": "a@unrelated-firm.com", "source_url": "https://e.net/\x00"},
        {"company_name": "".join(chr(0x4E00 + i * 7 % 20000) for i in range(3000)), "normalized_domain": "new.com", "email": "hr@new.com"},
        {"company_name": " ".join(hashlib.sha256(str(i).encode()).hexdigest() for i in range(120)), "normalized_domain": "new.com", "email": "hr@new.com"},
    ],
)
async def test_one_bad_record_does_not_lose_the_others(repo, db, add_company, bad):
    add_company("Acme", "acme.com")

    await repo.upsert_discovered_records([{**found("first@acme.com"), **bad}, found("hr@acme.com")])

    assert "hr@acme.com" in saved_emails(db)


async def test_two_requests_naming_the_same_domain_at_once_both_succeed(repo, db, add_company):
    for n in range(15):
        add_company(f"Acme{n}")
        domain = f"acme{n}.com"
        await asyncio.gather(
            *(
                repo.upsert_discovered_records(
                    [found(f"{who}@{domain}", company_name=name, normalized_domain=domain, domain_confirmed=True)]
                )
                for who, name in [("a", f"Acme{n}"), ("b", f"Acme{n} India"), ("c", f"Acme{n}")]
            )
        )

    assert len(saved_emails(db)) == 45
