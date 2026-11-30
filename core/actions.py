"""Commands Poppy can resolve without granting a model desktop access."""

from dataclasses import dataclass
import re
import unicodedata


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


@dataclass(frozen=True)
class Action:
    kind: str
    value: str = ""


def _normalize(text):
    return " ".join(unicodedata.normalize("NFC", text).casefold().split()).rstrip(".!?।…")


def needs_screen(question):
    phrase = _normalize(question).replace("’", "'")
    return phrase == "look here" or bool(_SCREEN_QUESTION.search(phrase))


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
