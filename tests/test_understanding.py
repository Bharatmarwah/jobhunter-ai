"""What the app does with everyday messages: typos, missing words and follow-ups."""

import pytest


@pytest.fixture
def company_in(add_company, db):
    def add(name, region, category=None, contacts=()):
        cid = add_company(name, name.lower().replace(" ", "") + ".com", contacts)
        db.execute("UPDATE companies SET region = %s, category = %s WHERE id = %s", (region, category, cid))

    return add


def names(state):
    return [m["company_name"] for m in state["db_matches"]]


async def test_the_llm_reads_the_message_exactly_as_typed(say):
    message = "Find hrs trch compaines, bangalore, mail jobs.bangalore@emai.com"
    await say(message, intents=["discover_companies"], region="Bengaluru")

    assert message in say.prompts[0]


async def test_an_email_address_is_never_respelled(say):
    state = await say(
        "Draft a mail to jobs.bangalore@emai.com",
        intents=["draft_email"],
        recipient_email="jobs.bengaluru@email.com",
    )

    assert state["recipient_email"] == "jobs.bangalore@emai.com"


@pytest.mark.parametrize(
    "message, read_as",
    [
        ("find hr of google", "Google"),
        ("find hr of gogle", "Google"),
        ("Find hcltech hr", "HCLTech"),
        ("hr of make my trip", "MakeMyTrip"),
        ("hr at contact energy", "Contact Energy"),
    ],
)
async def test_a_company_the_user_named_is_looked_up(say, message, read_as):
    state = await say(message, raw_company_name=read_as)

    assert (state["intents"], state["raw_company_name"]) == (["lookup_hr"], read_as)
    assert state["is_valid"]


async def test_initials_stay_as_typed(say, add_company):
    add_company("TCS", "tcs.com", ["hr@tcs.com"])

    state = await say("tcs hr", raw_company_name="Tata Consultancy Services", company_as_typed="tcs")

    assert names(state) == ["TCS"]


@pytest.mark.parametrize("invented", ["Infosys", "tech company", "the companies"])
async def test_a_company_the_user_did_not_name_is_not_looked_up(say, invented):
    state = await say("find me some hr contact", raw_company_name=invented)

    assert not state.get("raw_company_name")
    assert "Which company" in state["final_response"]


async def test_an_invented_company_does_not_fall_back_to_the_previous_one(say):
    await say("Find HR for Acme", raw_company_name="Acme")
    state = await say("find hr of the other one", raw_company_name="Infosys")

    assert "Which company" in state["final_response"]


@pytest.mark.parametrize(
    "message, reading",
    [
        ("find hr in delhi", {"region": "Delhi"}),
        ("find hr of tech company in delhi", {"region": "Delhi", "result_filter": "tech"}),
        ("Find hrs information trch compaines located noidda", {"region": "Noida", "result_filter": "tech"}),
        ("hr in dilli", {"region": "Delhi"}),
    ],
)
async def test_hr_in_a_place_finds_companies_there(say, company_in, message, reading):
    company_in("Acme Software", "delhi ncr", contacts=["hr@acmesoftware.com"])
    company_in("Elsewhere Software", "pune", contacts=["hr@elsewheresoftware.com"])

    state = await say(message, **reading)

    assert state["intents"] == ["discover_companies"]
    assert names(state) == ["Acme Software"]


async def test_old_and_new_city_names_are_the_same_place(say, company_in):
    company_in("Acme", "bengaluru")

    state = await say("companies in bangalore", intents=["discover_companies"], region="Bangalore")

    assert names(state) == ["Acme"]


async def test_a_place_the_user_did_not_name_is_ignored(say, company_in):
    company_in("Acme Software", "pune")

    state = await say("tech companies", intents=["discover_companies"], region="Delhi", result_filter="tech")

    assert state["region"] is None
    assert names(state) == ["Acme Software"]


async def test_a_guessed_tag_does_not_hide_every_company(say, company_in):
    company_in("Acme", "pune")

    state = await say("fintech companies in pune", intents=["discover_companies"], region="Pune", tag="fintech")

    assert names(state) == ["Acme"]


async def test_tech_search_puts_known_tech_first_and_says_the_rest_are_unlabelled(say, company_in):
    company_in("Blue Door", "pune", contacts=["hr@bluedoor.com"])
    company_in("Green Farm", "pune", category="Agriculture", contacts=["hr@greenfarm.com"])
    company_in("Zed", "pune", category="Cloud Dev", contacts=["hr@zed.com"])

    state = await say("tech companies in pune", intents=["discover_companies"], region="Pune", result_filter="tech")

    assert names(state) == ["Zed", "Blue Door"]
    assert "industry" in state["final_response"]
    # What is shown is what a later "draft for all" or sheet export uses.
    assert state["result_filter"] is None


async def test_a_job_is_not_a_company(say, company_in):
    company_in("Native", "delhi ncr")

    state = await say(
        "job for react native in delhi",
        intents=["discover_companies", "lookup_hr"],
        region="Delhi",
        role_keywords=["react native"],
    )

    assert state["intents"] == ["discover_companies"]
    assert not state.get("raw_company_name")


async def test_a_follow_up_sees_the_previous_message_and_can_reuse_its_place(say, company_in):
    company_in("Acme", "delhi ncr")
    await say("job for react native in delhi", intents=["discover_companies"], region="Delhi", role_keywords=["react native"])

    state = await say(
        "for web development", intents=["discover_companies"], region="Delhi", role_keywords=["web development"]
    )

    assert "job for react native in delhi" in say.prompts[-1]
    assert (state["region"], state["role_keywords"]) == ("delhi ncr", ["web development"])


async def test_the_answer_to_a_question_is_read_together_with_the_question(say):
    await say("find me some hr contact")
    state = await say("hcltech", raw_company_name="HCLTech")

    assert "Which company" in say.prompts[-1]
    assert state["raw_company_name"] == "HCLTech"


async def test_a_plain_request_after_a_draft_is_not_an_edit_of_it(say):
    await say("Find HR for Acme", raw_company_name="Acme")
    state = await say("find hr of Professional Couriers", raw_company_name="Professional Couriers")

    assert state["intents"] == ["lookup_hr"]


@pytest.mark.parametrize(
    "message, intents, company, region",
    [
        ("find hr of google", ["lookup_hr"], "google", None),
        ("Find HR for Sysminds", ["lookup_hr"], "Sysminds", None),
        ("Find hcltech hr", ["lookup_hr"], "hcltech", None),
        ("find hr in delhi", ["discover_companies"], None, "delhi ncr"),
        ("find hr of tech company in delhi", ["discover_companies"], None, "delhi ncr"),
        ("job for react native in delhi", ["discover_companies"], None, "delhi ncr"),
        ("draft a mail to jobs.bangalore@acme.com for a backend role", ["draft_email"], None, None),
        ("add them to my google sheet", ["manage_sheet"], None, None),
    ],
)
async def test_simple_requests_still_work_when_the_llm_is_down(say, message, intents, company, region):
    state = await say(message, offline=True)

    assert (state["intents"], state.get("raw_company_name"), state.get("region")) == (intents, company, region)


async def test_tech_company_is_understood_when_the_llm_is_down(say, company_in):
    company_in("Green Farm", "pune", category="Agriculture")
    company_in("Zed", "pune", category="Cloud Dev")

    assert names(await say("find hr of tech company in pune", offline=True)) == ["Zed"]


async def test_replies_do_not_show_internals(say, add_company):
    add_company("Acme", "acme.com", ["hr@acme.com"])

    reply = (await say("Find HR for Acme", raw_company_name="Acme"))["final_response"]

    assert "hr@acme.com" in reply
    for word in ("PostgreSQL", "conf=", "http", "hr_direct"):
        assert word not in reply


def recipient(state):
    """Who the pending approval or question is about to write to."""
    value = state["__interrupt__"][0].value
    return value.get("recipients") or value["recipient_email"]


@pytest.fixture
def two_companies(add_company):
    add_company("Acme", "acme.com", ["hr@acme.com"])
    add_company("Infosys", "infosys.com", ["hr@infosys.com"])


@pytest.mark.parametrize(
    "message, read_as, typed",
    [
        ("write an email to P&G hr", "Procter & Gamble", "P&G"),
        ("mmt ko bhi mail likh do", "MakeMyTrip", "mmt"),
        ("इन्फोसिस को मेल लिखो", "Infosys", "इन्फोसिस"),
    ],
)
async def test_a_short_or_hindi_name_is_not_replaced_by_the_previous_company(
    say, two_companies, message, read_as, typed
):
    await say("Find HR for Acme", raw_company_name="Acme")
    state = await say(message, intents=["draft_email"], raw_company_name=read_as, company_as_typed=typed)

    assert state["raw_company_name"] != "Acme"
    assert "__interrupt__" not in state or recipient(state) != "hr@acme.com"


async def test_a_company_that_cannot_be_confirmed_is_asked_about_before_drafting(say, two_companies):
    await say("Find HR for Acme", raw_company_name="Acme")
    state = await say("write a mail to msft", intents=["draft_email"], raw_company_name="Microsoft")

    assert "Which company" in state["final_response"]
    assert names(state) == ["Acme"], "earlier results stay available"


async def test_a_quote_that_is_not_in_the_message_proves_nothing(say):
    state = await say("find me some hr contact", raw_company_name="Infosys", company_as_typed="Infosys")

    assert "Which company" in state["final_response"]


async def test_initials_find_a_company_stored_under_its_full_name(say, add_company):
    add_company("Procter & Gamble", "pg.com", ["hr@pg.com"])

    state = await say("hr at P&G", raw_company_name="Procter & Gamble", company_as_typed="P&G")

    assert names(state) == ["Procter & Gamble"]


async def test_ordinary_words_are_not_initials(say, add_company):
    add_company("Arya Technologies", "aryatechnologies.com", ["hr@aryatechnologies.com"])

    state = await say("find hr at arya tech", raw_company_name="Arya Technologies")

    assert names(state) == ["Arya Technologies"]


async def test_same_email_to_another_company_is_a_new_email(say, two_companies, db):
    await say("Find HR for Acme", raw_company_name="Acme")
    state = await say(
        "same email but to Infosys", intents=["draft_email"], raw_company_name="Infosys", is_revision=True
    )

    assert recipient(state) == "hr@infosys.com"


async def test_mail_everyone_at_a_company_means_that_company(say, two_companies, company_in):
    company_in("Shoppers", "mumbai", contacts=["hr@shoppers.com"])
    await say("mumbai companies", intents=["discover_companies"], region="Mumbai")
    state = await say(
        "mail everyone at Infosys", intents=["draft_email"], raw_company_name="Infosys", draft_all=True
    )

    assert recipient(state) == ["hr@infosys.com"]


async def test_a_new_search_does_not_keep_the_old_recipient(say, two_companies, company_in):
    company_in("Shoppers", "mumbai", contacts=["hr@shoppers.com"])
    await say("Find HR for Acme", raw_company_name="Acme")
    state = await say("find hr in mumbai and write a mail", intents=["discover_companies", "draft_email"], region="Mumbai")

    assert recipient(state) == "hr@shoppers.com"


async def test_the_company_under_discussion_can_be_meant_without_naming_it(say, add_company):
    add_company("Acme", "acme.com", ["hr@acme.com"])
    await say("Find HR for Acme, acme.com", raw_company_name="Acme", normalized_domain="acme.com")
    await say("thanks", intents=["general"])
    state = await say("search again for more of their contacts", raw_company_name="Acme")

    assert names(state) == ["Acme"]
    assert state["normalized_domain"] == "acme.com"


@pytest.mark.parametrize(
    "message, reading",
    [
        ("tech companies in baroda", {"region": "Vadodara"}),
        ("tech companies in brda", {"region": "Vadodara", "region_as_typed": "brda"}),
        ("tech companies in UK", {"region": "UK"}),
    ],
)
async def test_short_and_old_place_names_are_kept(say, message, reading):
    state = await say(message, intents=["discover_companies"], result_filter="tech", **reading)

    assert state["region"] == reading["region"].lower()


async def test_the_user_is_told_when_a_place_was_not_understood(say, company_in):
    company_in("Acme Software", "pune")
    state = await say("tech companies in xqzt", intents=["discover_companies"], region="Delhi", result_filter="tech")

    assert "place" in state["final_response"]


async def test_a_few_exact_role_matches_are_topped_up_with_software_companies(say, company_in, db):
    company_in("Rail Corp", "pune")
    db.execute("UPDATE companies SET hiring_roles = '{software engineer}' WHERE name = 'Rail Corp'")
    company_in("Zed", "pune", category="Software")

    state = await say(
        "software engineer jobs in pune", intents=["discover_companies"], region="Pune", role_keywords=["software engineer"]
    )

    assert names(state) == ["Rail Corp", "Zed"]


async def test_unexpected_value_shapes_do_not_change_the_meaning(say, company_in, two_companies):
    company_in("Shoppers", "mumbai", category="Retail")
    await say("Find HR for Acme", raw_company_name="Acme")

    assert names(await say("hr of Infosys and Zed", raw_company_name=["Infosys", "Zed"])) == ["Infosys"]
    state = await say("retail in mumbai", intents=["discover_companies"], region=["Mumbai"], result_filter="retail")
    assert names(state) == ["Shoppers"]
