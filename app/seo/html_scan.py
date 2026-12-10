"""A small HTML reader for the SEO audit and the page teardown: it keeps the parts of a page those two look at and nothing else.

Standard library only (html.parser), so it needs no install and reads a saved page, a fixture or a fetched one the same way. It collects the title, the meta description, headings, links, buttons,
forms with their fields (label, type, required, hidden), the scripts (source and inline text), iframes, images, `tel:` and `mailto:` links, `<address>` text and the JSON-LD blocks. It does not
run JavaScript, so a form or a pixel that a script adds after load is not seen; the teardown says so in its report.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from html.parser import HTMLParser

CAPTURE = {"title", "h1", "h2", "a", "button", "address", "label", "script"}


@dataclass
class Field:
    name: str
    type: str
    id: str = ""
    required: bool = False
    placeholder: str = ""
    label: str = ""
    autocomplete: str = ""


@dataclass
class Form:
    action: str = ""
    method: str = "get"
    id: str = ""
    fields: list[Field] = field(default_factory=list)
    submit_texts: list[str] = field(default_factory=list)
    fieldsets: int = 0
    step_markers: int = 0


@dataclass
class Link:
    href: str
    text: str
    css: str = ""


@dataclass
class Page:
    title: str = ""
    meta_description: str = ""
    h1: list[str] = field(default_factory=list)
    h2: list[str] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    buttons: list[Link] = field(default_factory=list)
    forms: list[Form] = field(default_factory=list)
    script_srcs: list[str] = field(default_factory=list)
    inline_scripts: list[str] = field(default_factory=list)
    iframes: list[str] = field(default_factory=list)
    image_srcs: list[str] = field(default_factory=list)
    jsonld: list[object] = field(default_factory=list)
    address_text: list[str] = field(default_factory=list)
    body_text: str = ""

    @property
    def tel_links(self) -> list[str]:
        return [l.href[4:].strip() for l in self.links if l.href.lower().startswith("tel:")]

    @property
    def mailto_links(self) -> list[str]:
        return [l.href[7:].split("?")[0].strip() for l in self.links if l.href.lower().startswith("mailto:")]


def _squash(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


class _Scan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.page = Page()
        self._open: list[list] = []          # [tag, attrs, text parts, fields made while open]
        self._form: Form | None = None
        self._labels: dict[str, str] = {}
        self._text: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = {k: (v or "") for k, v in attrs}
        if tag in ("script", "style", "noscript"):
            self._skip += 1 if tag != "script" else 0
        if tag in CAPTURE:
            self._open.append([tag, a, [], []])
        if tag == "script" and a.get("src"):
            self.page.script_srcs.append(a["src"])
        elif tag == "meta" and a.get("name", "").lower() == "description":
            self.page.meta_description = a.get("content", "").strip()
        elif tag == "iframe" and a.get("src"):
            self.page.iframes.append(a["src"])
        elif tag == "img" and a.get("src"):
            self.page.image_srcs.append(a["src"])
        elif tag == "form":
            self._form = Form(action=a.get("action", ""), method=a.get("method", "get").lower(), id=a.get("id", ""))
            self.page.forms.append(self._form)
        elif tag == "fieldset" and self._form is not None:
            self._form.fieldsets += 1
        elif tag in ("input", "select", "textarea") and self._form is not None:
            kind = a.get("type", "text").lower() if tag == "input" else tag
            if kind in ("submit", "button", "image"):
                if a.get("value"):
                    self._form.submit_texts.append(a["value"].strip())
                return
            f = Field(name=a.get("name", ""), type=kind, id=a.get("id", ""), required="required" in a or a.get("aria-required") == "true",
                      placeholder=a.get("placeholder", ""), autocomplete=a.get("autocomplete", ""))
            self._form.fields.append(f)
            for entry in self._open:
                if entry[0] == "label":
                    entry[3].append(f)
        if self._form is not None and tag != "form":
            marks = (a.get("class", "") + " " + a.get("id", "")).lower()
            if "data-step" in a or "step" in marks.split() or any(w.startswith("step-") or w.startswith("step_") or w.endswith("-step") for w in marks.split()):
                self._form.step_markers += 1

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        self.handle_starttag(tag, attrs)

    def handle_data(self, data: str) -> None:
        for entry in self._open:
            entry[2].append(data)
        if not self._skip and not any(e[0] == "script" for e in self._open):
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("style", "noscript") and self._skip:
            self._skip -= 1
        if tag == "form":
            self._form = None
        for i in range(len(self._open) - 1, -1, -1):
            if self._open[i][0] == tag:
                _t, a, parts, made = self._open.pop(i)
                self._finish(tag, a, _squash(parts), "".join(parts), made)
                break

    def _finish(self, tag: str, a: dict, text: str, raw: str, made: list) -> None:
        p = self.page
        if tag == "title":
            p.title = text
        elif tag == "h1":
            p.h1.append(text)
        elif tag == "h2":
            p.h2.append(text)
        elif tag == "a":
            p.links.append(Link(a.get("href", ""), text, a.get("class", "")))
        elif tag == "button":
            p.buttons.append(Link(a.get("type", "submit"), text, a.get("class", "")))
            if self._form is not None and a.get("type", "submit").lower() == "submit" and text:
                self._form.submit_texts.append(text)
        elif tag == "address":
            p.address_text.append(text)
        elif tag == "label":
            if a.get("for"):
                self._labels[a["for"]] = text
            for f in made:
                if not f.label:
                    f.label = text
        elif tag == "script":
            if a.get("type", "").lower() == "application/ld+json":
                try:
                    p.jsonld.append(json.loads(raw))
                except ValueError:
                    pass
            elif raw.strip() and not a.get("src"):
                p.inline_scripts.append(raw)

    def close(self) -> None:
        super().close()
        for form in self.page.forms:
            for f in form.fields:
                if not f.label and f.id in self._labels:
                    f.label = self._labels[f.id]
        self.page.body_text = _squash(self._text)


def scan(html: str) -> Page:
    """Read one HTML document into a Page."""
    s = _Scan()
    s.feed(html)
    s.close()
    return s.page
