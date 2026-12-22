"""Every email carries the same words twice: plain text, and HTML so a phone does not show lines broken mid-sentence."""
import email
import email.policy
import html
import re

from leadengine.outreach import senders

BODY = ("[DEMO REDIRECT] Written for Owen Achterberg <owen@tallyfern.example>.\n\nHi Owen,\n\n"
        "I noticed one of your job postings mentions helping engineering prepare evidence for your upcoming SOC 2 audit.\n\n"
        "Is R&D <b>involved</b>?\n\nBest,\nRachit Arora\n\n--\nRachit Arora\nGrowth Lead, Sprinto")


def parts():
    raw = senders.build_message(None, "me@second.example.org", "Who collects it?", BODY, reply_to="me@second.example.org").as_bytes()
    m = email.message_from_bytes(raw, policy=email.policy.default)
    return m, m.get_body(("plain",)).get_content(), m.get_body(("html",)).get_content()


def test_both_versions_say_the_same():
    m, plain, rich = parts()
    assert m.get_content_type() == "multipart/alternative" and m["To"] == "me@second.example.org"
    assert [p.get_content_type() for p in m.iter_parts()] == ["text/plain", "text/html"]
    assert plain.strip() == BODY
    assert html.unescape(re.sub(r"</?(?:div|p|br)>", "", rich)).split() == BODY.split()


def test_a_long_sentence_stays_on_one_line_and_short_lines_keep_their_breaks():
    _, _, rich = parts()
    assert "helping engineering prepare evidence for your upcoming SOC 2 audit.</p>" in rich
    assert "Best,<br>\nRachit Arora</p>" in rich


def test_text_in_an_email_never_becomes_html():
    _, _, rich = parts()
    assert "&lt;owen@tallyfern.example&gt;" in rich and "R&amp;D &lt;b&gt;involved&lt;/b&gt;" in rich
    assert set(re.findall(r"<(\w+)", rich)) == {"div", "p", "br"}
