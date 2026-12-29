"""Which domain a chat message establishes for a company, across turns."""

import pytest


async def test_a_new_company_does_not_inherit_the_previous_domain(say):
    await say("Find HR for Acme, acme.com", raw_company_name="Acme", normalized_domain="acme.com")
    state = await say("add Globex to the google sheet", intents=["manage_sheet"], raw_company_name="Globex")

    assert (state["raw_company_name"], state["normalized_domain"]) == ("Globex", None)


async def test_a_new_domain_does_not_attach_to_the_previous_company(say):
    await say("Find HR for Acme", raw_company_name="Acme")
    state = await say("add globex.com to the google sheet", intents=["manage_sheet"], normalized_domain="globex.com")

    assert (state["raw_company_name"], state["normalized_domain"]) == (None, "globex.com")


@pytest.mark.parametrize(
    "message",
    ["Find HR for Globex, my portfolio is surajdev.dev", "Find HR for Globex, not acme.com"],
)
async def test_an_unrelated_domain_in_the_message_is_ignored(say, message):
    state = await say(message, raw_company_name="Globex", normalized_domain=None)

    assert state["normalized_domain"] is None


async def test_a_domain_is_kept_as_typed_even_if_the_llm_respells_it(say):
    state = await say(
        "Find HR for Sysminds, sysminds.com", raw_company_name="Sysmind", normalized_domain="sysmind.com"
    )

    assert state["normalized_domain"] == "sysminds.com"


async def test_domain_the_llm_missed_is_used_when_it_fits_the_company(say):
    state = await say("Find HR for Acme, acme.com", raw_company_name="Acme", normalized_domain=None)

    assert state["normalized_domain"] == "acme.com"
