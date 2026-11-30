"""Commands Poppy can resolve without granting a model desktop access."""

from dataclasses import dataclass
import re
import unicodedata
from urllib.parse import urlsplit


MAX_NOTE_LENGTH = 4000

_COMMANDS = {
    "show_time": ("how much time is left", "show focus time", "time left",
                  "timer mein kitna time baaki hai", "timer e koto somoy baki",
                  "टाइमर में कितना समय बाकी है", "টাইমারে কত সময় বাকি"),
    "start": ("start focus timer", "start the focus timer", "start the timer",
              "focus timer shuru karo", "timer ta shuru koro", "टाइमर शुरू करो", "টাইমার শুরু করো"),
    "pause": ("pause focus timer", "pause the focus timer", "pause the timer",
              "timer pause karo", "timer ta pause koro", "टाइमर रोक दो", "টাইমার পজ করো"),
    "resume": ("resume focus timer", "resume the focus timer", "resume the timer",
               "timer phir se chalao", "timer ta abar chalu koro", "टाइमर फिर से चलाओ", "টাইমার আবার চালু করো"),
}
_TAB_NAMES = {
    "Home": ("होम", "হোম"),
    "Music": ("म्यूज़िक", "म्यूजिक", "মিউজিক", "ম্যুজিক"),
    "Calendar": ("कैलेंडर", "ক্যালেন্ডার"),
    "Clipboard": ("क्लिपबोर्ड", "ক্লিপবোর্ড"),
    "Docs": ("डॉक्स", "ডক্স"),
    "Desktops": ("डेस्कटॉप", "ডেস্কটপ"),
    "Timer": ("टाइमर", "টাইমার"),
    "Shelf": ("शेल्फ", "শেলফ"),
    "Notes": ("नोट्स", "নোটস"),
}
_NOTE = re.compile(
    r"^(?:note this|make a note|note karo|note koro|नोट करो|নোট করো)(?:[,:\s]+)(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_SCREEN_QUESTION = re.compile(
    r"^(?:(?:can|could|would) you )?(?:please )?(?:look (?:at|on)|see|read|describe|explain|check|inspect)"
    r"\b.*\b(?:my screen|the screen|this screen|my desktop)\b"
    r"|^(?:what|where|which|who|how)\b.*\b(?:on (?:my|the|this) screen|(?:my|this) screen (?:show|say))"
    r"|^(?:what (?:can|do) you see|describe what you see|what(?:'s| is) this)$"
)
_OPEN_APP = re.compile(r"^(?:(?:can|could|would) you )?(?:please )?open (.+)$")
_BROWSER_TABS = re.compile(
    r"^(?:(?:can|could) you )?(?:list|show(?: me)?|tell me|read|what|which|how many)\b.*\btabs?\b"
)
_DISCORD_GREETING = re.compile(r"^(?:(?:can|could|would) you )?(?:please )?"
                                r"(?:say|send) (hi|hello|hey)(?: to (.+?))? (?:in|on) discord$", re.I)


@dataclass(frozen=True)
class Action:
    kind: str
    value: str = ""


def _normalize(text):
    return " ".join(unicodedata.normalize("NFC", text).casefold().split()).rstrip(".!?।…")


def needs_screen(question):
    phrase = _normalize(question).replace("’", "'")
    return phrase == "look here" or bool(_SCREEN_QUESTION.search(phrase))


def open_app_name(text):
    phrase = _normalize(text).removesuffix(" please")
    if phrase in {"opendia", "opendi"}:
        return "dia"
    match = _OPEN_APP.fullmatch(phrase)
    if not match:
        return None
    name = match[1]
    return "dia" if name in {"di", "d i", "dia browser"} else name


def browser_address(text):
    match = re.fullmatch(r"(?:(?:can|could|would) you )?(?:please )?open (.+)", text.strip(), re.I)
    if not match:
        return None
    address = re.sub(r"\s+dot\s+", ".", match[1], flags=re.I).strip()
    if not re.match(r"^https?://", address, re.I):
        address = address.rstrip(".!?")
        if not re.fullmatch(r"(?:[a-z\d](?:[a-z\d-]*[a-z\d])?\.)+[a-z]{2,24}", address, re.I):
            return None
        address = "https://" + address
    if any(char.isspace() or ord(char) < 32 or char in '\\"<>' for char in address):
        return None
    try:
        parts = urlsplit(address)
        if parts.hostname and not parts.username and not parts.password:
            return address
    except ValueError:
        pass
    return None


def wants_browser_tabs(text):
    phrase = _normalize(text).removeprefix("ask ").removeprefix("please ")
    if phrase in {"list tabs", "show tabs", "show me the tabs"}:
        return True
    return bool(_BROWSER_TABS.match(phrase) and re.search(
        r"\b(open|opened|opening|browser|dia|chrome|brave|edge|firefox|right now)\b", phrase))


def discord_greeting(text):
    phrase = " ".join(text.split()).rstrip(".!?").removesuffix(" please")
    match = _DISCORD_GREETING.fullmatch(phrase)
    if match:
        return match[1].capitalize() + "!", match[2] or ""
    return None


def scheduled_open(text):
    match = re.fullmatch(r"open (.+?) in (\d{1,3}) (second|minute)s?", _normalize(text))
    if match:
        name, amount, unit = match.groups()
        seconds = int(amount) * (60 if unit == "minute" else 1)
        return open_app_name("open " + name), seconds
    return None


def text_to_type(text):
    match = re.fullmatch(r"(?:(?:can|could|would) you )?(?:please )?type\s+(.+)", text.strip(), re.I | re.S)
    if not match:
        return None
    value = match[1].strip()
    if len(value) >= 2 and (value[0], value[-1]) in {('"', '"'), ("“", "”")}:
        value = value[1:-1]
    return value or None


def parse_action(text, enabled_tabs):
    text = text.strip()
    if not text or len(text) > MAX_NOTE_LENGTH + 32:
        return None
    note = _NOTE.fullmatch(text)
    if note:
        content = note[1].strip()
        return Action("note", content) if 0 < len(content) <= MAX_NOTE_LENGTH else None

    command = _normalize(text).removesuffix(" please").removeprefix("please ")
    for kind, phrases in _COMMANDS.items():
        if any(command == _normalize(phrase) for phrase in phrases):
            return Action(kind)
    for tab in enabled_tabs:
        for name in (tab, *_TAB_NAMES.get(tab, ())):
            name = _normalize(name)
            if command in {f"open {name}", f"{name} kholo", f"{name} ta kholo",
                           f"{name} खोलो", f"{name} খোলো", f"{name} খোল", f"{name}টা খোলো"}:
                return Action("tab", tab)
    return None
