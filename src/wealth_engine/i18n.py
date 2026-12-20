"""English / Portuguese support.

Texts are written in English in the code and marked with _() (or N_() where they are only
defined, to be translated when shown). The Portuguese translations live in
locales/pt/messages.po, a plain text file: edit it and reload the page. The language is chosen
per request from the "lang" cookie (set by the EN | PT switch); Portuguese is the default.
"""

import ast
import re
from contextvars import ContextVar
from datetime import date, datetime
from pathlib import Path

from wealth_engine.config import PACKAGE_DIR

LANGUAGES = {"pt": "PT", "en": "EN"}
DEFAULT_LANGUAGE = "pt"
COOKIE = "lang"
HTML_LANG = {"pt": "pt-PT", "en": "en"}
LOCALES_DIR = PACKAGE_DIR / "locales"

_current: ContextVar[str] = ContextVar("language", default=DEFAULT_LANGUAGE)

MONTHS = {
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "pt": ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"],
}
MONTHS_LONG = {
    "en": [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ],
    "pt": [
        "janeiro",
        "fevereiro",
        "março",
        "abril",
        "maio",
        "junho",
        "julho",
        "agosto",
        "setembro",
        "outubro",
        "novembro",
        "dezembro",
    ],
}


def get_language() -> str:
    return _current.get()


def set_language(lang: str | None):
    """Set the language for the current request; returns a token for reset_language."""
    return _current.set(lang if lang in LANGUAGES else DEFAULT_LANGUAGE)


def reset_language(token) -> None:
    _current.reset(token)


# --- catalog -----------------------------------------------------------------------------


class Catalog:
    def __init__(self) -> None:
        self.messages: dict[str, str] = {}
        self.plurals: dict[str, list[str]] = {}


_cache: dict[str, tuple[float, Catalog]] = {}


def _unquote(chunks: list[str]) -> str:
    return "".join(ast.literal_eval(c) for c in chunks)


def parse_po(text: str) -> Catalog:
    """Read a gettext .po file (msgid / msgid_plural / msgstr / msgstr[n], no contexts)."""
    cat = Catalog()
    entry: dict[str, list[str]] = {}
    key: str | None = None

    def flush():
        if "msgid" in entry:
            msgid = _unquote(entry["msgid"])
            if "msgid_plural" in entry:
                forms = [
                    _unquote(entry[k]) for k in sorted(k for k in entry if k.startswith("msgstr["))
                ]
                if msgid and all(forms):
                    cat.plurals[msgid] = forms
            else:
                msgstr = _unquote(entry.get("msgstr", ['""']))
                if msgid and msgstr:
                    cat.messages[msgid] = msgstr
        entry.clear()

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            if not line:
                flush()
                key = None
            continue
        m = re.match(r'^(msgid|msgid_plural|msgstr(?:\[\d+\])?)\s+(".*")$', line)
        if m:
            if m.group(1) == "msgid" and "msgid" in entry:
                flush()
            key = m.group(1)
            entry[key] = [m.group(2)]
        elif line.startswith('"') and key:
            entry[key].append(line)
    flush()
    return cat


def catalog(lang: str) -> Catalog | None:
    """The catalog for a language, re-read whenever its file changes."""
    path: Path = LOCALES_DIR / lang / "messages.po"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    cached = _cache.get(lang)
    if cached is None or cached[0] != mtime:
        cached = (mtime, parse_po(path.read_text(encoding="utf-8")))
        _cache[lang] = cached
    return cached[1]


# --- translating -------------------------------------------------------------------------


def gettext(message: str, **values) -> str:
    cat = catalog(get_language()) if get_language() != "en" else None
    text = cat.messages.get(message, message) if cat else message
    return text % values if values else text


def plural_form(singular: str, plural: str, n: int) -> str:
    """The translated singular or plural text for n, not yet filled in."""
    cat = catalog(get_language()) if get_language() != "en" else None
    forms = cat.plurals.get(singular) if cat else None
    if forms:
        return forms[0] if n == 1 else forms[-1]
    return singular if n == 1 else plural


def ngettext(singular: str, plural: str, n: int, **values) -> str:
    values.setdefault("num", n)
    return plural_form(singular, plural, n) % values


_ = gettext


def N_(message: str) -> str:
    """Mark a text for translation where it is defined; translate it with _() when shown."""
    return message


class LazyText:
    """A text translated each time it is shown, for labels defined when the app starts."""

    __slots__ = ("message",)

    def __init__(self, message: str) -> None:
        self.message = message

    def __str__(self) -> str:
        return gettext(self.message)

    def __html__(self) -> str:
        from markupsafe import escape

        return str(escape(str(self)))

    def __repr__(self) -> str:
        return f"L_({self.message!r})"

    def __eq__(self, other) -> bool:
        return str(self) == str(other)

    def __hash__(self) -> int:
        return hash(self.message)

    def __lt__(self, other) -> bool:
        return str(self) < str(other)

    def __len__(self) -> int:
        return len(str(self))

    def __add__(self, other) -> str:
        return str(self) + str(other)

    def __radd__(self, other) -> str:
        return str(other) + str(self)

    def __format__(self, spec: str) -> str:
        return format(str(self), spec)

    def __getattr__(self, name: str):
        return getattr(str(self), name)


def L_(message: str) -> LazyText:
    """A label defined at start-up and translated whenever it is displayed."""
    return LazyText(message)


# --- formatting --------------------------------------------------------------------------


def format_date(value: date | datetime | None, fmt: str = "%d %b %Y") -> str:
    """strftime with month names in the current language."""
    if value is None:
        return ""
    lang = get_language()
    month = value.month - 1
    fmt = fmt.replace("%b", MONTHS[lang][month]).replace("%B", MONTHS_LONG[lang][month])
    return value.strftime(fmt)
