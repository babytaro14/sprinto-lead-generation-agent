"""The formatting of an email written in the editor. The HTML comes from a browser, goes out by email and is shown
with innerHTML, so nothing is passed through: it is read and written again from a short list of tags and styles."""
import html
import re
from html.parser import HTMLParser

INLINE = {"b", "strong", "i", "em", "u", "s", "strike", "del", "a", "span"}
BLOCKS = {"div", "p", "ul", "ol", "li", "blockquote"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
# Their content is not writing, so it goes with them. (embed has no content and no end tag: it is simply skipped.)
DROP = {"script", "style", "title", "template", "noscript", "iframe", "object", "svg", "math", "textarea", "select",
        "noembed", "noframes", "xmp", "plaintext"}
MAX_DEPTH = 40
# Characters nobody can see, or that reorder what is seen: the checked words must be the words that are read.
UNSEEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b\u202a-\u202e\u2066-\u2069\ud800-\udfff\ufeff]")

# ---- styles -----------------------------------------------------------------------------------------------------
NUMBER = r"(?:\d{1,4}(?:\.\d{1,6})?|\.\d{1,6})"
LIMITS = {"px": 100, "pt": 75, "em": 8, "ex": 8}      # a huge margin would push words off the screen
FONT_SIZES = {"x-small": .75, "small": .8125, "medium": 1, "large": 1.125, "x-large": 1.5, "xx-large": 2,
              "xxx-large": 2}
STEPS = {"smaller": .8125, "larger": 1.125}            # these, like em and %, build on the size around them
TAG_SIZES = {1: .75, 2: .8125, 3: 1, 4: 1.125, 5: 1.5, 6: 2, 7: 2}      # <font size>
WORDS = {"font-weight": r"normal|bold|bolder|lighter|[1-9]00", "font-style": r"normal|italic|oblique",
         "text-align": r"left|right|center|justify|start|end",
         "text-decoration": r"(?:none|underline|line-through|overline)(?: (?:underline|line-through|overline)){0,2}"}


def _color(v):
    v = v.lower()
    if re.fullmatch(r"#(?:[0-9a-f]{3}|[0-9a-f]{6})", v):
        return v
    m = re.fullmatch(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*1(?:\.0+)?\s*)?\)", v)
    if m and all(int(n) <= 255 for n in m.groups()):      # no see-through colours: they hide words
        return "rgb({},{},{})".format(*m.groups())
    return v if re.fullmatch(r"[a-z]{3,20}", v) and v != "transparent" else None


def _length(v):
    m = re.fullmatch(f"({NUMBER})(px|pt|em|ex)", v)
    return v if v == "0" or (m and float(m[1]) <= LIMITS[m[2]]) else None


def _em(size, scale):
    """The size the reader sees is held to 0.75-2, however deeply it is nested: em builds on `scale`, the size around."""
    return f"{round(min(2, max(.75, size)) / scale, 4):g}em"


def _font_size(v, scale):
    v = v.lower()
    if v in FONT_SIZES:
        return _em(FONT_SIZES[v], scale)
    if v in STEPS:
        return _em(STEPS[v] * scale, scale)
    m = re.fullmatch(f"({NUMBER})(em|rem|px|pt|%)", v)
    if not m:
        return None
    per = {"em": 1 / scale, "%": 100 / scale, "rem": 1, "px": 16, "pt": 12}[m[2]]
    return _em(float(m[1]) / per, scale)


def _font_family(v):
    names = []
    for part in v.split(",")[:8]:
        part = part.strip()
        if len(part) > 1 and part[0] == part[-1] and part[0] in "\"'":
            part = part[1:-1].strip()
        if not re.fullmatch(r"-?[A-Za-z][A-Za-z0-9 _-]{0,60}", part):
            return None
        names.append(f"'{part}'" if " " in part else part)
    return ", ".join(names)


def _value(prop, v, scale):
    if prop in ("color", "background-color"):
        return _color(v)
    if prop == "font-size":
        return _font_size(v, scale)
    if prop == "font-family":
        return _font_family(v)
    v = " ".join(re.sub(r"\([^()]*\)", lambda m: m[0].replace(" ", ""), v.lower()).split())
    if prop in WORDS:
        return v if re.fullmatch(WORDS[prop], v) else None
    parts = v.split()
    if prop in ("margin", "padding", "padding-left"):
        most = 1 if prop == "padding-left" else 4
        ok = 0 < len(parts) <= most and all(_length(p) or (p == "auto" and prop == "margin") for p in parts)
        return v if ok else None
    if prop in ("border", "border-left"):
        parts = [p if p in ("none", "solid", "dashed", "dotted", "double") else _length(p) or _color(p) for p in parts]
        return " ".join(parts) if 0 < len(parts) <= 3 and all(parts) else None
    return None


def _styles(style, scale):
    """The allowed declarations of a style attribute, as {property: value}."""
    out = {}
    if "\\" in style or "/*" in style:         # escapes and comments can disguise anything
        return out
    for decl in style.split(";"):
        prop, _, v = decl.partition(":")
        prop, v = prop.strip().lower(), v.strip()
        prop = "text-decoration" if prop == "text-decoration-line" else prop
        v = _value(prop, v, scale) if v else None
        if v:
            out[prop] = v
    return out


def _font_styles(a, scale):
    """What the editor's <font color face size> means, as styles."""
    out = {}
    color = _color((a.get("color") or "").strip())
    if color:
        out["color"] = color
    face = _font_family(a.get("face") or "")
    if face:
        out["font-family"] = face
    m = re.fullmatch(r"\s*([+-]?)(\d{1,2})\s*", a.get("size") or "")
    if m:
        n = int(m[2]) if not m[1] else 3 + int(m[1] + m[2])
        size = TAG_SIZES[min(7, max(1, n))]
        if size != 1 or abs(scale - 1) > .001:      # "normal" says something only inside another size
            out["font-size"] = _em(size, scale)
    return out


def _link(href):
    ok = (href and len(href) <= 2000 and href.isprintable() and " " not in href
          and re.fullmatch(r"(?:https?://(?![/?#])|mailto:)[^<>\"`\\]+", href, re.I))
    return href if ok else None


# ---- cleaning ---------------------------------------------------------------------------------------------------
class _Clean(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.stack = [], []        # stack: (tag as written, closing markup, where it opened in out, text size)
        self.dropping, self.depth = None, 0

    def _close(self, i):
        """Close everything from stack[i] up. Formatting around nothing is removed, so it never counts as formatting."""
        while len(self.stack) > i:
            tag, end, at, _ = self.stack.pop()
            if end and len(self.out) == at + 1 and (tag in INLINE or tag in ("font", "ul", "ol")):
                self.out.pop()
            elif end:
                self.out.append(end)

    def _last(self, *tags):
        return next((i for i in range(len(self.stack) - 1, -1, -1) if self.stack[i][0] in tags), None)

    def handle_starttag(self, tag, attrs):
        if self.dropping:
            self.depth += tag == self.dropping
            return
        if tag in DROP:
            self.dropping, self.depth = tag, 1
            return
        if tag == "br":
            self.out.append("<br>")
            return
        if tag not in INLINE | BLOCKS | HEADINGS | {"font"}:
            return
        # What a browser closes by itself is closed here too, so the editor shows the structure that is stored.
        if tag in BLOCKS | HEADINGS and (i := self._last("p")) is not None:
            self._close(i)
        if tag == "a" and (i := self._last("a")) is not None:
            self._close(i)
        if tag == "li" and (i := self._last("li", "ul", "ol")) is not None and self.stack[i][0] == "li":
            self._close(i)
        if len(self.stack) >= MAX_DEPTH:
            return
        a = {}
        for k, v in attrs:
            a.setdefault(k, v or "")         # a browser keeps the first of two
        scale = self.stack[-1][3] if self.stack else 1
        styles, name, extra = _styles(a.get("style", ""), scale), tag, ""
        if tag in HEADINGS:
            name, styles = "div", {**styles, "font-weight": "bold"}
        elif tag == "font":
            name, styles = "span", {**_font_styles(a, scale), **styles}
        elif tag == "a":
            href = _link(a.get("href"))
            if not href:
                self.stack.append((tag, "", len(self.out), scale))      # unwrapped: the words stay
                return
            extra = f' href="{html.escape(href)}" target="_blank" rel="noopener noreferrer"'
        if name == "span" and not styles:
            self.stack.append((tag, "", len(self.out), scale))
            return
        if styles:
            extra += ' style="' + html.escape("; ".join(f"{k}:{v}" for k, v in styles.items())).replace("&#x27;", "'") + '"'
        if "font-size" in styles:
            scale *= float(styles["font-size"][:-2])
        self.stack.append((tag, f"</{name}>", len(self.out), scale))
        self.out.append(f"<{name}{extra}>")

    def handle_startendtag(self, tag, attrs):
        if tag in ("svg", "math"):           # these really can close themselves
            return
        self.handle_starttag(tag, attrs)
        if not self.dropping and tag != "br" and self.stack and self.stack[-1][0] == tag and tag not in BLOCKS:
            self._close(len(self.stack) - 1)

    def handle_endtag(self, tag):
        if self.dropping:
            self.depth -= tag == self.dropping
            if not self.depth:
                self.dropping = None
        elif tag == "br":                    # browsers read </br> as a line break
            self.out.append("<br>")
        elif (i := self._last(tag)) is not None:
            self._close(i)

    def handle_data(self, data):
        data = UNSEEN.sub("", data.replace("\r\n", "\n").replace("\r", "\n"))
        if data and not self.dropping:
            self.out.append(html.escape(data, quote=False))


def clean(markup):
    """Safe, balanced HTML with only the formatting the editor offers. No images, ever."""
    markup = markup or ""
    while "<![" in markup:                   # Word's "<![if ...]>" can make the parser raise
        markup = re.sub(r"<!\[[^>]*>?", "", markup)
    p = _Clean()
    p.feed(markup)
    p.close()
    p._close(0)
    return "".join(p.out)


# ---- the same words as plain text -------------------------------------------------------------------------------
def _squash(text):
    """Spacing as a browser shows it: runs collapse, hard spaces stay."""
    return re.sub(r"[ \t\n\r\f]+", " ", text).strip(" ").replace("\xa0", " ")


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines, self.cur, self.prefix, self.gap = [], "", "", False
        self.lists, self.quote, self.link = [], 0, None

    def line(self, always=False):
        """End the current line. A block edge only does so if something is on it; <br> always does."""
        if not always and not self.cur.strip(" \t\n\r\f"):
            self.cur = ""
            return
        if self.gap and self.lines and self.lines[-1]:
            self.lines.append("")
        text = ("> " * self.quote + self.prefix + _squash(self.cur)).rstrip()
        self.lines.append(text)
        self.cur, self.prefix, self.gap = "", "", False

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.line(always=True)
            if self.link:
                self.link[1] += " "
        elif tag == "a":
            self.link = [dict(attrs)["href"], ""]
        elif tag in BLOCKS:
            self.line()
            if tag == "p":
                self.gap = True
            elif tag in ("ul", "ol"):
                self.lists.append([tag, 0])
            elif tag == "blockquote":
                self.quote += 1
            elif tag == "li":
                kind = self.lists[-1] if self.lists else ["ul", 0]
                kind[1] += 1
                self.prefix = "  " * max(0, len(self.lists) - 1) + (f"{kind[1]}. " if kind[0] == "ol" else "- ")

    def handle_endtag(self, tag):
        if tag == "a" and self.link:
            href, words = self.link
            shown = href[7:] if href.lower().startswith("mailto:") else href
            if _squash(words) not in (href, shown):
                self.cur += f" ({shown})"
            self.link = None
        elif tag in BLOCKS:
            self.line()
            if tag == "p":
                self.gap = True
            elif tag in ("ul", "ol"):
                self.lists.pop()
            elif tag == "blockquote":
                self.quote -= 1
            elif tag == "li":
                self.prefix = ""

    def handle_data(self, data):
        self.cur += data
        if self.link:
            self.link[1] += data


def to_text(markup):
    """The same words, as the writer saw them laid out: this is what is checked, learned from and sent as plain text."""
    p = _Text()
    p.feed(clean(markup))
    p.close()
    p.line()
    return re.sub(r"\n{3,}", "\n\n", "\n".join(p.lines)).strip()


def is_plain(markup):
    """Nothing but lines and paragraphs, so the plain text says it all."""
    return not re.search(r"<(?!/?(?:div|p|br)>)", clean(markup))
