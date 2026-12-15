from job_hunter.dedupe import dedupe_key, norm_company, norm_location
from job_hunter.text import has_term, html_to_text


def test_html_to_text_keeps_paragraphs_and_bullets():
    html = "<p>Build models.</p><ul><li>5+ years of Python</li><li>SQL &amp; Spark</li></ul>"
    assert html_to_text(html) == "Build models.\n- 5+ years of Python\n- SQL & Spark"


def test_html_to_text_handles_empty_and_breaks():
    assert html_to_text(None) == ""
    assert html_to_text("one<br>two<br/>three&nbsp;four") == "one\ntwo\nthree four"


def test_has_term_matches_whole_words_only():
    assert has_term("Senior Data Scientist, Growth", "data scientist")
    assert not has_term("International Sales Lead", "intern")
    assert has_term("Software Engineering Intern", "intern")
    assert has_term("Remote - US", "US")
    assert not has_term("Sydney, Australia", "US")
    assert not has_term("anything", "  ")


def test_company_names_from_different_sources_agree():
    assert norm_company("JPMorgan Chase & Co.") == norm_company("JPMorganChase")
    assert norm_company("Acme, Inc.") == norm_company("ACME")
    assert norm_company("Co") == "co"  # a name that is only a suffix is kept


def test_location_keeps_the_city():
    assert norm_location("New York, NY (HQ)") == norm_location("New York, NY") == "new york"
    assert norm_location("Remote - US") == "remote"


def test_same_job_from_two_sources_shares_a_key():
    a = dedupe_key("Ramp", "Software Engineer, Security", "New York, NY (HQ)")
    b = dedupe_key("Ramp Inc.", "Software Engineer - Security", "New York, NY")
    assert a == b


def test_titles_in_other_scripts_do_not_collide():
    a = dedupe_key("Databricks", "デリバリーソリューションアーキテクト", "Tokyo, Japan")
    b = dedupe_key("Databricks", "ソリューションエンジニア", "Tokyo, Japan")
    assert a != b
