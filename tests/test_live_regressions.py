"""Failures seen on the first live run (2026-12-21), pinned so they stay fixed."""
from leadengine import ingest, resolve
from leadengine.outreach import drafter, grounding
from leadengine.research import BOARD_RES, g2_slug_matches


def test_breezy_board_detected_from_careers_embed():
    href = "https://converge-cybersecurity-insurance.breezy.hr/embed/js?inline=true&group_by=dept"
    found = [(b, rx.match(href).group(1)) for b, rx in BOARD_RES if rx.match(href)]
    assert found == [("breezy", "converge-cybersecurity-insurance")]


def test_g2_namesake_product_rejected():
    assert not g2_slug_matches("Converge", "https://www.g2.com/products/converge-marketing-intelligence-platform/reviews")
    assert g2_slug_matches("Aurascape", "https://www.g2.com/products/aurascape/features")


def test_inline_citation_tags_stripped_and_number_check_passes():
    body = ("I noticed Converge is hiring for compliance (jd_compliance#0). Sprinto automates SOC 2 (seller#0), "
            "and collects evidence automatically [seller#1, seller#2].")
    clean = drafter.strip_ids(body)
    assert "#" not in clean and clean.endswith("automatically.")
    index = {"jd_compliance#0": {"text": "GRC Manager hiring compliance", "url": "u", "label": "l", "kind": "evidence",
                                 "topic": {"hiring", "compliance"}},
             "seller#0": {"text": "Sprinto automates SOC 2", "url": "", "label": "l", "kind": "seller", "topic": set()}}
    res = grounding.check("Subject", clean, [], index, company_name="Converge")
    assert not any("Number" in p for p in res["problems"])


def test_company_names_cleaned_and_outlet_suffix_ignored():
    assert ingest.clean_name("ORCA Computing Ltd (t/a ORCA Computing") == "ORCA Computing"
    assert ingest.clean_name("ORCA Computing)") == "ORCA Computing"
    ctx = resolve.context_words(resolve._OUTLET_SUFFIX.sub("", "Aurascape Raises $55 Million in Series B - SecurityWeek"),
                                name="Aurascape")
    assert "securityweek" not in ctx


def test_name_plus_word_domain_is_weakest_match():
    assert resolve.match_score("Nevis", "neviswealth.com") == 1
    assert resolve.match_score("Aurascape", "aurascape.ai") == 3
    assert resolve.pick_site("Converge", ["https://convergeins.com/", "https://convergence.com/"]) is None  # tie: unsure


def test_stage_read_from_the_article_sentence_about_this_round():
    text = ("Kara, which cools AI chips with lab-grown diamonds, has raised $8.2 million in a Series A round led by "
            "Lux Capital. The company previously raised a seed round in 2024.")
    st, why = ingest.stage_from_article(text, "Kara")
    assert st == "Series A" and "Lux Capital" in why


def test_older_round_in_the_article_is_not_taken_as_this_one():
    text = "Following its Series A last year, Acme has raised $40 million to expand. The round was led by Index."
    assert ingest.stage_from_article(text, "Acme") == (None, None)


def test_article_with_no_stage_gives_none():
    assert ingest.stage_from_article("ClickHouse raised $500 million from Goldman Sachs.", "ClickHouse") == (None, None)


def test_feed_list_leaves_out_sources_that_refuse_bots():
    urls = " ".join(ingest.NEWS_FEEDS.values())
    for blocked in ("news.google.com", "finsmes.com", "dealroom.co", "techfundingnews.com"):
        assert blocked not in urls


def test_roundup_rounds_need_a_verbatim_quote_and_take_the_stage_from_it(monkeypatch):
    post = ("The New York Tech Daily Funding Report. Ledgerline, a compliance workflow platform, raised $18M in a "
            "Series A led by Accel. Brightcup raised $3M in seed funding.")
    fake = {"rounds": [
        {"company": "Ledgerline", "quote": "Ledgerline, a compliance workflow platform, raised $18M in a Series A led by Accel.",
         "b2b_software": True},
        {"company": "Brightcup", "quote": "Brightcup raised $3M in a Series B.", "b2b_software": True},   # not in the post
        {"company": "Phantom", "quote": "Phantom raised $90M Series C", "b2b_software": True},          # invented
    ]}
    monkeypatch.setattr(ingest.llm, "ask_json", lambda prompt: fake)
    got = ingest.rounds_from_roundup(post)
    assert [(g["company"], g["stage"], g["amount"]) for g in got] == [("Ledgerline", "Series A", "$18M")]


def test_roundup_titles_detected():
    for t in ("The New York Tech Daily Funding Report: 12/18/2026", "Weekly funding round-up! All of the European startup",
              "The Week’s 10 Biggest Funding Rounds: Databricks, Ramp Lead"):
        assert ingest.ROUNDUP_TITLE.search(t)
    assert not ingest.ROUNDUP_TITLE.search("Ledgerline raises $18M Series A")


def test_pre_series_a_is_seed():
    assert ingest.stage_from_title("Bokra Raises $7.4 Million in Pre-Series A Round") == "Seed"
    assert ingest.stage_from_title("Dynolt raises $5 Mn in pre-Series A round") == "Seed"
    assert ingest.stage_from_title("Axis raises $34.5m Series A led by EBRD") == "Series A"


def test_bundled_headline_stage_belongs_to_the_right_company():
    t = "Beirut-born founder's Ramp hits $78B valuation, Mnzil raises $61.4M Series B"
    assert not ingest.stage_in_same_clause(t, "Ramp")
    assert ingest.stage_in_same_clause(t, "Mnzil")
    assert ingest.stage_in_same_clause("KERNEL Raises $60M Series B Led by Lightspeed", "KERNEL")
    assert ingest.stage_in_same_clause("Tera AI Raises $16M Series A - TechCrunch", "Tera AI")
