"""Formatting from the editor: cleaned before it is kept or sent, and never saying anything the plain text does not."""
import email.policy
import random
import re
from html.parser import HTMLParser

import pytest

from leadengine import db
from leadengine.outreach import review, rich, senders, sending

WORDS = "Hi Ana,\n\nI saw your GRC Manager opening. Who collects the audit evidence today?\n\nBest,\nTest"
HTML = ("<div>Hi Ana,</div><div><br></div><div>I saw your <b>GRC Manager</b> opening. Who collects the audit evidence "
        "today?</div><div><br></div><div>Best,<br>Test</div>")
ALLOWED = {"b", "strong", "i", "em", "u", "s", "strike", "del", "a", "span", "div", "p", "br", "ul", "ol", "li", "blockquote"}


class Audit(HTMLParser):
    """Fails on anything outside the allowlist, or on tags that do not balance."""
    def __init__(self, markup):
        super().__init__()
        self.open = []
        self.feed(markup)
        self.close()
        assert not self.open, markup

    def handle_starttag(self, tag, attrs):
        assert tag in ALLOWED, tag
        for k, v in attrs:
            assert k == "style" or (tag == "a" and k in ("href", "target", "rel")), (tag, k)
            if k == "href":
                assert re.match(r"(?i)(https?://|mailto:)", v), v
            if k == "style":
                assert not re.search(r"(?i)url|var\(|expression|@|\\|/\*|<", v), v
        if tag != "br":
            self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open.pop() == tag

    def handle_comment(self, data):
        raise AssertionError("comment")


def safe(markup):
    out = rich.clean(markup)
    Audit(out)
    assert rich.clean(out) == out, (markup, out, rich.clean(out))
    assert rich.to_text(out) == rich.to_text(markup)
    return out


HOSTILE = [
    '<img src=x onerror=alert(1)>hi', '<div onclick="alert(1)" id=a class=b>hi</div>',
    '<a href="javascript:alert(1)">hi</a>', '<a href="JaVaScRiPt:alert(1)">hi</a>',
    '<a href="java&#x09;script:alert(1)">hi</a>', '<a href="java\nscript:alert(1)">hi</a>',
    '<a href="&#106;avascript:alert(1)">hi</a>', '<a href="javascript&colon;alert(1)">hi</a>',
    '<a href=" https://ok.example">hi</a>', '<a href="data:text/html,<script>alert(1)</script>">hi</a>',
    '<a href="//evil.example">hi</a>', '<a href>hi</a>', '<span style="background:url(javascript:alert(1))">hi</span>',
    '<span style="background-color:url(x)">hi</span>', '<span style="width:expression(alert(1))">hi</span>',
    '<span style="color:expression(alert(1))">hi</span>', '<span style="color:var(--x)">hi</span>',
    '<span style="font-family:\'a\\\'; x:url(y)">hi</span>', '<span style="color:red/*;*/">hi</span>',
    '<span style="@import \'x\'">hi</span>', 'hi<script>alert(1)', 'hi<script>alert(1)</script >',
    'hi<style>body{display:none}', 'hi<svg><script>alert(1)</script></svg>', 'hi<svg><svg></svg><p>x</p></svg>',
    'hi<math><mtext><table><mglyph><style><img src=x onerror=alert(1)>', 'hi<textarea></div><img src=x>',
    'hi<noscript><p title="</noscript><img src=x onerror=alert(1)>">', 'hi<iframe srcdoc="<script>x</script>"></iframe>',
    'hi<object data=x><param name=a></object>', 'hi<template><template></template>secret</template>',
    '<b><i>hi</b></i></div></span>', '<<b>>hi<</b>', '<a href="https://a.example/&quot;onmouseover=alert(1)">hi</a>',
    '<span style="color:red&quot; onmouseover=&quot;alert(1)">hi</span>', 'hi<!--<img src=x>-->', 'hi<!-- <b>',
    '<![if !supportLists]>hi<![endif]>', 'hi<![x', 'hi<<![x>![y', 'hi<?php x ?><!DOCTYPE x>', 'hi<a href="https://',
    '&lt;script&gt;alert(1)&lt;/script&gt;',
]


@pytest.mark.parametrize("markup", HOSTILE)
def test_hostile_input_comes_out_harmless(markup):
    out = safe(markup)
    assert not re.search(r"(?i)<(script|img|svg|style|iframe)|<[^>]*(\son\w+=|javascript:|data:)", out)
    assert "secret" not in out


def sizes(markup):
    """The size each piece of text ends up at, as a mail app would work it out."""
    seen = [1]

    class Sizes(HTMLParser):
        def handle_starttag(self, tag, attrs):
            m = re.search(r"font-size:([\d.]+)em", dict(attrs).get("style") or "")
            if tag != "br":
                seen.append(seen[-1] * float(m[1]) if m else seen[-1])

        def handle_endtag(self, tag):
            seen.pop()

        def handle_data(self, data):
            out.append(round(seen[-1], 3))

    out = []
    Sizes().feed(safe(markup))
    return out


def test_nesting_cannot_shrink_or_blow_up_text():
    assert sizes('<span style="font-size:.75em">a' * 10 + "b" + "</span>" * 10)[-1] == .75
    assert sizes('<span style="font-size:.75em"><span style="font-size:small">a<font size="1">b</font></span></span>') == [.812, .75]
    for kept in ('<span style="font-size:2em">a<span style="font-size:0.5em">b</span></span>',       # Normal in Huge
                 '<span style="font-size:0.8125em">a<span style="font-size:2.4615em">b</span></span>'):   # Huge in Small
        assert rich.clean(kept) == kept
    assert 'font-size:0.5em">b' in rich.clean('<span style="font-size:2em"><span style="font-size:16px">b</span></span>')
    assert sizes('<font size="6">a<font size="3">b</font></font>') == [2, 1]
    assert "'" in safe('<a href="https://x.example/o\'neil">a</a>').replace("&#x27;", "'")


def test_dropped_content_goes_and_unknown_tags_keep_their_words():
    assert rich.clean("a<script>x</script><title>t</title><select><option>o</option></select>b") == "ab"
    assert rich.clean("<table><tr><td><custom>a</custom></td></tr></table><embed src=x> b<img src=y>") == "a b"
    assert rich.clean('<a href="javascript:x">words</a>') == "words"


def test_cleaning_twice_changes_nothing_whatever_goes_in():
    bits = HOSTILE + ["<p>", "</p>", "<div>", "</div>", "<ul>", "<ol>", "<li>", "</ul>", "<blockquote>", "<br>", "</br>",
                      "<b>", "</b>", "<a href='https://x.example/?a=1&b=2'>", "</a>", "<span>", "</span>", "<h2>", "</h3>",
                      "<font size=+2 color='#f00' face='Comic Sans MS'>", "</font>", " ", "\r\n", "&nbsp;", "&#13;",
                      "&#0;", "&#8203;", "\ud800", "&amp;lt;", "x", "word ", "<span style='font-size: 99px'>",
                      "<span style='font-size:.75em'>", "<span style='font-size:2.6667em'>", "<font size=3>", "<font size=6>"]
    pick = random.Random(7)
    for _ in range(1500):
        safe("".join(pick.choice(bits) for _ in range(pick.randint(1, 12))))
    safe("<div>" * 500 + "deep" + "</div>" * 500)


@pytest.mark.parametrize("markup,want", [
    ("<b>a</b><strong>a</strong><i>a</i><em>a</em><u>a</u><s>a</s><strike>a</strike><del>a</del>", None),
    ("<ul><li>a</li><li>b</li></ul><ol><li>c</li></ol>", None),
    ('<blockquote style="margin: 0 0 0 40px; border: none; padding: 0px;"><div>a</div></blockquote>',
     '<blockquote style="margin:0 0 0 40px; border:none; padding:0px"><div>a</div></blockquote>'),
    ('<blockquote style="margin:0px 0px 0px .8ex;border-left:1px solid rgb(204, 204, 204);padding-left:1ex">a</blockquote>',
     '<blockquote style="margin:0px 0px 0px .8ex; border-left:1px solid rgb(204,204,204); padding-left:1ex">a</blockquote>'),
    ('<div style="text-align: center;">a</div>', '<div style="text-align:center">a</div>'),
    ('<span style="color: rgb(255, 0, 0); background-color: #ff0">a</span>',
     '<span style="color:rgb(255,0,0); background-color:#ff0">a</span>'),
    ('<span style="font-weight: bold; font-style: italic; text-decoration-line: underline">a</span>',
     '<span style="font-weight:bold; font-style:italic; text-decoration:underline">a</span>'),
    ('<span style="font-family: &quot;Times New Roman&quot;, serif">a</span>',
     "<span style=\"font-family:'Times New Roman', serif\">a</span>"),
    ('<font face="Georgia" color="#336699" size="4">a</font>',
     '<span style="color:#336699; font-family:Georgia; font-size:1.125em">a</span>'),
    ('<font size="2">a</font><font size="3">b</font><font size="6">c</font><font size="1">d</font>',
     '<span style="font-size:0.8125em">a</span>b<span style="font-size:2em">c</span><span style="font-size:0.75em">d</span>'),
    ('<span style="font-size:100px">a</span><span style="font-size:12pt">b</span><span style="font-size:small">c</span>',
     '<span style="font-size:2em">a</span><span style="font-size:1em">b</span><span style="font-size:0.8125em">c</span>'),
    ("<h1>Title</h1>", '<div style="font-weight:bold">Title</div>'),
    ('<a href="HTTPS://x.example/p?a=1&amp;b=2">a</a>',
     '<a href="HTTPS://x.example/p?a=1&amp;b=2" target="_blank" rel="noopener noreferrer">a</a>'),
    ('<span style="margin-left:-9999px; margin:0 0 0 -99px; padding:9999px; color:transparent; font-size:1px">a</span>',
     '<span style="font-size:0.75em">a</span>'),
])
def test_each_toolbar_format_survives(markup, want):
    assert safe(markup) == (want or markup)
    assert not rich.is_plain(markup)


@pytest.mark.parametrize("markup,want", [
    ("Hi<div>there</div>", "Hi\nthere"),
    ("<div>a</div><div><br></div><div><br></div><div><br></div><div>b</div>", "a\n\nb"),
    ("<div>a<br></div><div>b</div>", "a\nb"),
    ("<p>a<br>\nb</p>\n<p>c</p>\n", "a\nb\n\nc"),
    ("a&nbsp;&nbsp;b\n   c<p>&nbsp;</p>d", "a  b c\n\nd"),
    ("x<ul><li>one</li><li><div>two</div></li></ul>y", "x\n- one\n- two\ny"),
    ("<ol><li>one<ul><li>in</li></ul></li><li>two</li></ol>", "1. one\n  - in\n2. two"),
    ("<blockquote><div>q1</div><div>q2</div></blockquote>after", "> q1\n> q2\nafter"),
    ('<a href="https://x.example">our page</a>', "our page (https://x.example)"),
    ('<a href="https://x.example">https://x.example</a>', "https://x.example"),
    ('<a href="mailto:a@x.example">a@x.example</a> <a href="mailto:a@x.example">mail me</a>',
     "a@x.example mail me (a@x.example)"),
])
def test_plain_text_reads_as_it_looked(markup, want):
    assert rich.to_text(markup) == want


def test_lines_and_paragraphs_alone_are_plain():
    assert rich.is_plain("<div>a</div><div><br></div><p>b<span>c</span><b></b> style= </p>")
    assert rich.to_text(senders.as_html(WORDS)) == WORDS


# ---- saving, approving, sending ----------------------------------------------------------------------------------
@pytest.fixture()
def draft(conn, listed):
    contact = conn.execute("SELECT id FROM contact WHERE company_id=?", (listed,)).fetchone()[0]
    did = conn.execute("INSERT INTO draft(company_id, contact_id, kind, subject, body, ai_subject, ai_body)"
                       " VALUES (?,?,'outreach','Your audit',?,'Your audit',?)", (listed, contact, WORDS, WORDS)).lastrowid
    conn.commit()
    return did


def test_formatting_is_saved_and_the_words_come_from_it(conn, draft):
    d = review.save_edit(conn, draft, "Your audit", "something else entirely, never shown", html=HTML)
    assert d["body"] == WORDS and d["body_html"] == rich.clean(HTML) and d["status"] == "edited"
    d = review.save_edit(conn, draft, "Your audit", "ignored", html=HTML.replace("today?", "right now?"))
    assert "right now?" in d["body"] and "right now?" in d["body_html"]


def test_a_change_of_formatting_alone_un_approves(conn, draft):
    review.approve(conn, draft, "Your audit", WORDS, html=HTML)
    d = review.save_edit(conn, draft, "Your audit", WORDS, html=HTML.replace("b>", "i>"))
    assert d["status"] == "edited" and d["approved_at"] is None and "<i>" in d["body_html"] and d["body"] == WORDS
    assert review.approve(conn, draft, "Your audit", WORDS, html=HTML)["status"] == "approved"
    d = review.save_edit(conn, draft, "Your audit", WORDS, html=senders.as_html(WORDS))    # formatting removed
    assert d["status"] == "edited" and d["body_html"] is None


def test_without_html_formatting_lives_only_as_long_as_the_words(conn, draft):
    review.save_edit(conn, draft, "Your audit", WORDS, html=HTML)
    d = review.approve(conn, draft, "Your audit", WORDS)
    assert d["status"] == "approved" and d["body_html"]
    d = review.save_edit(conn, draft, "A new subject", WORDS)
    assert d["body_html"] and d["status"] == "edited"
    d = review.save_edit(conn, draft, "A new subject", WORDS + "\nPS one more thing")
    assert d["body_html"] is None


def test_opening_a_plain_draft_in_the_editor_is_not_an_edit(conn, draft):
    conn.execute("UPDATE draft SET body=? WHERE id=?", (WORDS.replace("I saw", "I  saw"), draft))
    d = review.save_edit(conn, draft, "Your audit", "x", html=senders.as_html(WORDS))
    assert d["status"] == "pending" and d["body_html"] is None and "I  saw" in d["body"]


def sent_parts(conn, draft, monkeypatch, auto="off"):
    monkeypatch.setenv("REDIRECT_TO", "me@second.example.org")
    monkeypatch.setenv("AUTO_REPLY", auto)
    box = []
    monkeypatch.setattr(senders.DryRunSender, "send", lambda self, msg, thread_id=None: box.append(msg.as_bytes())
                        or {"message_id": "m", "thread_id": "t"})
    monkeypatch.setattr(senders, "get_sender", lambda conn=None: senders.DryRunSender())
    res = sending.send_draft(conn, draft, override_facts=True, learn_async=False)
    assert res["ok"], res
    m = email.message_from_bytes(box[0], policy=email.policy.default)
    return m.get_body(("plain",)).get_content(), m.get_body(("html",)).get_content()


@pytest.mark.parametrize("auto", ["off", "on"])
def test_both_parts_of_a_sent_email_carry_the_same_words(conn, draft, monkeypatch, auto):
    markup = HTML + '<ul><li>see <a href="https://sprinto.com">our page</a></li></ul>'
    review.approve(conn, draft, "Your audit", "", html=markup)
    plain, html = sent_parts(conn, draft, monkeypatch, auto)
    assert rich.to_text(html).split() == plain.split()
    assert "<b>GRC Manager</b>" in html and 'href="https://sprinto.com"' in html and "our page (https://sprinto.com)" in plain
    assert ("[DEMO REDIRECT]" if auto == "off" else "For Ana Diaz") in html and "--<br>" in html


@pytest.mark.parametrize("stored", ["<div>Completely <b>different</b> words</div>", "<script>x</script>"])
def test_formatting_that_disagrees_is_left_out(conn, draft, monkeypatch, stored):
    review.approve(conn, draft, "Your audit", WORDS)
    conn.execute("UPDATE draft SET body_html=? WHERE id=?", (stored, draft))
    plain, html = sent_parts(conn, draft, monkeypatch)
    assert "different" not in html and "script" not in html
    assert html.strip() == senders.as_html(plain.strip()).strip()


def test_the_stored_value_is_cleaned_again_before_it_is_sent(conn, draft, monkeypatch):
    review.approve(conn, draft, "Your audit", WORDS)
    conn.execute("UPDATE draft SET body_html=? WHERE id=?", (HTML + "<img src=x onerror=a>", draft))
    _, html = sent_parts(conn, draft, monkeypatch)
    assert "<b>GRC Manager</b>" in html and "<img" not in html


def test_an_old_database_gains_the_column(path):
    with db.connect(path) as c:
        c.execute("ALTER TABLE draft DROP COLUMN body_html")
    db._initialised.discard(path)
    with db.connect(path) as c:
        assert "body_html" in {r[1] for r in c.execute("PRAGMA table_info(draft)")}
