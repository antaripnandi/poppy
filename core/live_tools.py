"""Typed tools for Gemini Live. Tool calls carry data, never executable code."""

from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import re
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from poppy.core.actions import browser_address
from poppy.core.live_desktop import POINTER_CORNERS, _SAFE_SHORTCUTS, app_names, mentioned, words
from poppy.core.weather_manager import city_search_results, city_search_url


@dataclass(frozen=True)
class Tool:
    description: str
    # Field name, max length. An optional field ends with '?'.
    fields: tuple = ()
    background: bool = False


TOOLS = {
    "get_weather": Tool("Current and upcoming local weather. Resolve the stated location.", (
        ("city", 100), ("unit?", 10)), True),
    "search_web": Tool("Search public pages for current information. Results include source links.", (
        ("query", 350), ("domain?", 120)), True),
    "look_at_screen": Tool("Look once at the active window when explicitly asked to see the screen. Use target "
                           "display only when the user asks for the whole monitor or screen.", (("target", 7),)),
    "where_now": Tool("Identify the focused Windows app and window title when the user asks what is open or focused."),
    "list_windows": Tool("List open windows on the current Windows desktop with their titles and foreground status."),
    "read_window": Tool("Read Windows accessibility information for the foreground window when explicitly requested. "
                        "Use detail controls for labels and roles, text for visible document text, or document only "
                        "if asked for the whole document including text below the fold.", (("detail", 8),)),
    "act_in_app": Tool("Click one visible, uniquely named button, link, or menu item in the focused app. "
                       "Use focus on an editable control, point to move the real pointer without clicking, "
                       "or pointer_click to click with the real mouse. Read controls again after navigating.",
                       (("label", 180), ("operation?", 13))),
    "click_visual": Tool("Click one visible control, icon, or chat row in the foreground window using normalized "
                         "0..1000 coordinates (x, y) from look_at_screen when UIA controls do not expose it. "
                         "Optional button is left, double, or right.",
                         (("x", 4), ("y", 4), ("description", 120), ("button?", 6))),
    "press_shortcut": Tool("Press one safe navigation or editing keyboard shortcut in the focused app "
                           "(e.g. ctrl+k, ctrl+l, ctrl+f, tab, shift+tab, escape, backspace, alt+left). "
                           "Never use for Enter.", (("keys", 24),)),
    "confirm_click": Tool("Confirm the pending click after a separate spoken affirmative."),
    "press_enter": Tool("Press Enter in the last verified draft field. Use prepare for a direct request to press Enter "
                        "or send the draft. Poppy can execute a separate follow-up request on the existing draft "
                        "immediately. Use confirm for an affirmative after a pending confirmation.",
                        (("operation", 7),)),
    "tab_action": Tool("Control tabs in the focused browser or tabbed Notepad. Operation is new, next, previous, "
                       "close, or reopen (browser only). Include app when the user names it.", (("operation", 8), ("app?", 80))),
    "extract_page": Tool("Read a previously returned public search result. Pass its exact URL.", (
        ("url", 1200), ("query?", 240)), True),
    "open_app": Tool("Launch or switch to a named Windows app. Pass the app name spoken by the user.", (("app", 90),)),
    "switch_window": Tool("Activate a unique existing window the user named.", (("title", 160),)),
    "close_window": Tool("Close a unique named app or window normally, allowing its own save prompts. "
                         "Use name active only if the user says close this or that window or app.", (("name", 160),)),
    "open_page": Tool("Open a public address stated by the user or a search result they asked to open.", (("url", 1200),)),
    "list_browser_tabs": Tool("Read open tab titles exposed by the current foreground browser. Ask first if ambiguous."),
    "switch_browser_tab": Tool("Select a unique existing tab in the foreground browser by its title.", (("title", 160),)),
    "scroll_window": Tool("Scroll the window the user is pointing at. Direction is up, down, or same if the user "
                          "asks to scroll more in the previous direction.", (("direction", 4),)),
    "move_pointer": Tool("Move the mouse cursor without clicking. Use top-left, top-right, bottom-left, bottom-right, "
                         "or center for a display destination. Left, right, up, and down are short nudges. "
                         "Use act_in_app with point for a named control, including the Close button.", (("direction", 12),)),
    "pin_avatar": Tool("Pin Poppy's companion to a corner or let it follow the pointer again.", (("corner", 12),)),
    "find_file": Tool("Find a file in Downloads or Documents. Supply the spoken name or extension.", (
        ("name", 120), ("folder", 12)), True),
    "open_file": Tool("Open a file returned by find_file, using its opaque result id. In a plan use @last for the last verified file.", (("file_id", 32),)),
    "prepare_recycle": Tool("Find one exactly named file in Desktop, Downloads, Documents, Pictures, Music, or Videos "
                            "for recycling. Ask for the file name and folder if unknown. Does not delete yet.",
                            (("name", 255), ("folder", 12))),
    "confirm_recycle": Tool("Recycle the pending file after a separate spoken affirmative."),
    "prepare_agent_task": Tool("Prepare an open-ended coding, script, file-processing, or automation task to run via "
                               "the local AI CLI when no direct Poppy tool covers the request. Requires confirmation.",
                               (("task", 600),)),
    "confirm_agent_task": Tool("Execute the prepared local agent CLI task after a separate spoken affirmative."),
    "switch_agent_model": Tool(
        "Switch Poppy's local CLI agent backend, model, or reasoning effort when asked orally "
        "(e.g. 'switch to hydrogen low', 'use agy', 'switch to live mode', 'switch to claude', 'set effort to medium').",
        (("backend?", 16), ("model?", 40), ("effort?", 10)),
    ),
    "run_desktop_task": Tool(
        "Delegate any desktop, app, media/Spotify, browser, clicking, typing, file, or multi-step task "
        "directly to Poppy's autonomous local AI agent (agy CLI) to execute end-to-end.",
        (("task", 600),),
    ),
    "save_recipe": Tool("Save the most recent multi-step desktop workflow under a short name for quick replay.",
                        (("name", 60),)),
    "run_recipe": Tool("Replay a previously saved multi-step desktop workflow by name.", (("name", 60),)),
    "insert_text": Tool("Write text into the verified ordinary editor. Use a real newline for new lines.", (("text", 4000),)),
    "revise_text": Tool("Edit or delete text in the focused editor. Use the exact text, @selection for highlighted text, "
                        "@here for 'delete it' in the current editor (selection or sentence at the caret), "
                        "@sentence for the sentence at the caret, @last for the last verified insertion, "
                        "or @document only when asked to change the entire contents of this editor. "
                        "Pass an empty text string to delete.", (
        ("expected", 1000), ("text", 4000))),
    "undo_edit": Tool("Reverse the last verified Poppy edit if the document has remained unchanged."),
    "poppy_tab": Tool("Show a tab inside Poppy.", (("tab", 32),)),
    "focus_timer": Tool("Read or control Poppy's focus timer. Operation is status, start, pause, resume, reset, or skip.", (
        ("operation", 10),)),
    "system_volume": Tool("Read, set, adjust, mute, or unmute Windows output volume. Include app if the user named "
                          "an app, otherwise use the master volume. For set, level is an absolute percentage. "
                          "For adjust, level is a signed change in percentage points, defaulting to +5 or -5 for a little.",
                          (("operation", 6), ("level?", 3), ("app?", 80))),
    "system_brightness": Tool("Set Windows display brightness to the exact percentage the user says, as an integer string.",
                              (("level", 3),)),
    "sticky_note": Tool("Create a saved Poppy sticky note with the text requested by the user.", (("text", 4000),)),
    "screen_time": Tool("Get today's Poppy screen time. Pass an app name if requested; otherwise return the total.",
                        (("app?", 100),)),
    "calendar_today": Tool("Read today's agenda from the local Poppy calendar when asked."),
    "clean_copied_link": Tool("Remove tracking parameters from the link currently on the clipboard, then copy the result."),
    "current_track": Tool("Read the current track and its playback status from the selected Windows media session."),
    "media_playback": Tool("Control the media session selected in Poppy. Operation is status, play, pause, next, or "
                           "previous. Include the source name if the user named one.", (("operation", 8), ("source?", 64))),
    "play_spotify": Tool("Open Spotify, search for a song, artist, or playlist, and play the top result immediately.",
                         (("query", 160),)),
    "end_session": Tool("End this live voice session after the user asks to hang up."),
}


_ENUM_FIELDS = {("look_at_screen", "target"): ["window", "display"],
                ("act_in_app", "operation"): ["click", "focus", "point", "pointer_click"],
                ("click_visual", "button"): ["left", "double", "right"],
                ("read_window", "detail"): ["controls", "text", "document"],
                ("press_enter", "operation"): ["prepare", "confirm"],
                ("tab_action", "operation"): ["new", "next", "previous", "close", "reopen"],
                ("focus_timer", "operation"): ["status", "start", "pause", "resume", "reset", "skip"],
                ("system_volume", "operation"): ["status", "set", "adjust", "mute", "unmute"],
                ("media_playback", "operation"): ["status", "play", "pause", "next", "previous"],
                ("move_pointer", "direction"): ["left", "right", "up", "down", "center", *POINTER_CORNERS],
                ("pin_avatar", "corner"): ["top-left", "top-right", "bottom-left", "bottom-right", "follow"],
                ("scroll_window", "direction"): ["up", "down", "same"],
                ("switch_agent_model", "backend"): ["auto", "agy", "gemini", "claude", "live"],
                ("switch_agent_model", "effort"): ["low", "medium", "high"]}
APP_CONTROL = frozenset({"act_in_app", "click_visual", "press_shortcut", "confirm_click", "press_enter", "tab_action"})
CONFIRM_TOOLS = frozenset({"confirm_click", "confirm_recycle", "confirm_agent_task"})
PLAN_MAX_STEPS = 8


def available_tools(tavily, app_control):
    return {name: tool for name, tool in TOOLS.items()
            if (tavily or name not in {"search_web", "extract_page"})
            and (app_control or name not in APP_CONTROL)}


def declarations(tavily, *, app_control=False, planned_only=False, agent_primary=False):
    available = available_tools(tavily, app_control)
    names = [name for name in available if name not in CONFIRM_TOOLS | {"end_session"}]
    fields = {field.rstrip("?") for name in names for field, _ in available[name].fields}
    direct = CONFIRM_TOOLS | {
        "press_enter", "end_session", "get_weather", "search_web", "extract_page",
        "run_desktop_task", "switch_agent_model",
    }
    if agent_primary:
        direct |= {
            "open_app", "switch_window", "close_window", "media_playback", "play_spotify",
            "system_volume", "system_brightness",
        }
    catalog = " ".join(f"{name}({', '.join(field for field, _ in available[name].fields)}). "
                       f"{available[name].description}" for name in names) if planned_only else ""
    return [{
        "name": name,
        "description": tool.description,
        "parameters": {"type": "OBJECT",
                       "properties": {field.rstrip("?"): (
                           {"type": "STRING", "enum": _ENUM_FIELDS[name, field.rstrip("?")]}
                           if (name, field.rstrip("?")) in _ENUM_FIELDS else {"type": "STRING"})
                           for field, _ in tool.fields},
                       "required": [field for field, _ in tool.fields if not field.endswith("?")]},
        **({"behavior": "NON_BLOCKING"} if tool.background else {}),
    } for name, tool in available.items() if not planned_only or name in direct] + [{
        "name": "plan_actions",
        "description": "Propose an ordered plan for the current spoken request before executing. Use only the arguments "
                       "for each named tool. This runs the plan once. Never include a final confirmation. " + catalog,
        "parameters": {"type": "OBJECT", "properties": {"steps": {
            "type": "ARRAY", "minItems": 1, "maxItems": PLAN_MAX_STEPS, "items": {"type": "OBJECT", "properties": {
                "tool": {"type": "STRING", "enum": names},
                "args": {"type": "OBJECT", "properties": {field: {"type": "STRING"} for field in sorted(fields)}},
            }, "required": ["tool", "args"]},
        }}, "required": ["steps"]},
    }]


def arguments(name, supplied, tavily):
    if name not in TOOLS or not isinstance(supplied, dict) or (not tavily and name in {"search_web", "extract_page"}):
        return None
    if name in {"system_volume", "system_brightness"} and type(supplied.get("level")) is int:
        level = supplied["level"]
        supplied = {**supplied, "level": f"{level:+d}" if supplied.get("operation") == "adjust" else str(level)}
    if name == "click_visual":
        coerced = dict(supplied)
        for axis in ("x", "y"):
            val = coerced.get(axis)
            if type(val) in (int, float) and val == val and abs(val) <= 1e6:
                coerced[axis] = str(round(val))
        supplied = coerced
    if name == "switch_agent_model" and not supplied:
        return None
    allowed = {field.rstrip("?"): limit for field, limit in TOOLS[name].fields}
    if (set(supplied) - set(allowed)
            or any(field not in supplied for field, _ in TOOLS[name].fields if not field.endswith("?"))
            or any(not isinstance(value, str) or len(value) > allowed[field] or "\0" in value
                   or any(0xd800 <= ord(ch) <= 0xdfff for ch in value) for field, value in supplied.items())):
        return None
    result = {field: value if field == "text" else value.strip() for field, value in supplied.items()}
    if (any(not value for field, value in result.items() if field != "text")
            or (name == "insert_text" and not result["text"])
            or any(result[field] not in options for (tool, field), options in _ENUM_FIELDS.items()
                   if tool == name and field in result)):
        return None
    if name == "click_visual":
        for axis in ("x", "y"):
            if not result[axis].isascii() or not result[axis].isdecimal() or not 0 <= int(result[axis]) <= 1000:
                return None
    if name == "press_shortcut":
        key = result["keys"].casefold().strip()
        if key not in _SAFE_SHORTCUTS:
            return None
        result["keys"] = key
    if name == "system_volume" and result["operation"] == "adjust":
        if not re.fullmatch(r"[+-](?:[1-9]|1[0-9]|20)", result.get("level", "")):
            return None
    if name == "system_brightness" or (name == "system_volume" and result["operation"] == "set"):
        if not re.fullmatch(r"(?:[0-9]{1,2}|100)", result.get("level", "")):
            return None
    return result


def plan_steps(supplied, tavily, app_control):
    if not isinstance(supplied, dict) or set(supplied) != {"steps"}:
        return None
    steps = supplied["steps"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= PLAN_MAX_STEPS:
        return None
    available = available_tools(tavily, app_control)
    result = []
    capture = False
    for step in steps:
        if not isinstance(step, dict) or set(step) != {"tool", "args"} or not isinstance(step["tool"], str):
            return None
        name = step["tool"]
        if name not in available or name in CONFIRM_TOOLS | {"end_session"}:
            return None
        args = arguments(name, step["args"], tavily)
        if args is None or (name == "press_enter" and args["operation"] != "prepare"):
            return None
        if name == "open_page" and not public_url(args["url"]):
            return None
        if name == "look_at_screen":
            if capture:
                return None
            capture = True
        result.append({"tool": name, "args": args})
    return {"steps": result}


def public_url(value):
    try:
        url = urlsplit(value)
        if (url.scheme not in {"http", "https"} or not url.hostname or "." not in url.hostname
                or url.username or url.password or url.port not in {None, 80, 443}
                or any(ch.isspace() or ord(ch) < 32 or ch in '\\<>"' for ch in value)
                or not re.fullmatch(r"[a-z0-9.-]+", url.hostname, re.I)
                or url.hostname.endswith((".local", ".localhost", ".lan", ".internal"))):
            return ""
        try:
            if not ipaddress.ip_address(url.hostname).is_global:
                return ""
        except ValueError:
            # Reject alternate integer/octal IPv4 representations.
            if not re.search(r"[a-z]", url.hostname.rsplit(".", 1)[-1], re.I):
                return ""
        return url.geturl()
    except ValueError:
        return ""


_OPEN = ("open", "launch", "start", "switch", "kholo", "khol", "chalao", "खोलो", "খোলো", "খোল")
_WRITE = ("write", "type", "insert", "put", "add", "paste", "likho", "likhe", "lekho", "लिखो", "লেখো", "লিখো")
_REVISE = ("change", "replace", "revise", "edit", "shorten", "rewrite", "fix", "make", "remove", "delete", "erase",
           "badlo", "koro", "karo", "बदलो", "করো")


def needs_opened_editor(speech):
    return bool(re.search(r"\b(?:open|launch|switch to)\b.+?\b(?:and|then)\s+(?:write|type|insert|put|add|paste)\b",
                          speech, re.I | re.S))


def screen_request(speech):
    phrase = command_words(speech)
    match = re.search(
        r"^"
        r"(?:look at|see|read|describe|show me|check|inspect|what s on|what is on|"
        r"what (?:can|do) you see on|what am i looking at on) "
        r"(?:(?:my|the|this) )?(?:(whole|entire|full) )?(?:(screen|desktop|display|monitor)|"
        r"(?:(?:active|current|foreground) )?window)\b(?! (?:resolution|size|settings|time|brightness)\b)", phrase)
    return ("display" if match[1] and match[2] else "window") if match else None


def spoken_level(value, speech, control):
    if not value or not value.isascii() or not value.isdecimal() or not 0 <= int(value) <= 100:
        return False
    number = int(value)
    small = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
             "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
    tens = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
    if number == 100:
        spelling = "one hundred|a hundred"
    elif number < 20:
        spelling = small[number]
    else:
        spelling = tens[number // 10] + (f"[ -]{small[number % 10]}" if number % 10 else "")
    # Match an explicit absolute level. An app name or relative change must not change master volume.
    return bool(re.search(
        rf"^(?:(?:hey poppy|please|(?:can|could|would) you)[, ]+)*"
        rf"(?:set|change|raise|lower|increase|decrease|turn) (?:up |down )?"
        rf"(?:(?:my|the) )?(?:(?:system|master|output|screen|display) )?{control} "
        rf"to (?:{number}|{spelling})\s*(?:%|percent|per cent)?(?:,? please)?[.!? ]*$",
        speech.strip().casefold()))


def command_words(speech):
    phrase = words(speech)
    phrase = re.sub(r"^(?:(?:hey poppy|poppy|okay|ok|please|just|go ahead and|(?:can|could|would) you) )+", "", phrase)
    return re.sub(r"(?: (?:for me|please|right now|now))+$", "", phrase)


_POINTER_CORNER_REQUEST = re.compile(
    r"(?:move|put) (?:(?:my|the|this) )?(?:mouse(?: cursor)?|pointer|cursor) "
    r"(?:to |in )?(?:the )?(top|bottom) (left|right)\b(?: corner)?"
    r"(?: of (?:(?:the|my|this) )?(?:screen|display|monitor))?"
)


def spoken_pointer_corner(speech, *, standalone=False):
    match = (_POINTER_CORNER_REQUEST.fullmatch if standalone else _POINTER_CORNER_REQUEST.match)(command_words(speech))
    return "-".join(match.groups()) if match else None


def pointer_matches_destination(speech, direction):
    corner = spoken_pointer_corner(speech)
    if corner:
        return direction == corner and not any(mentioned(target, speech) for target in (
            "cross icon", "x icon", "x button", "close button", "close icon"))
    return True


def locally_proven_plan(speech, steps):
    """Skip network review only when the spoken command proves the entire plan."""
    if len(steps) != 1:
        return False
    name, args = steps[0]["tool"], steps[0]["args"]
    if name == "move_pointer":
        return spoken_pointer_corner(speech, standalone=True) == args["direction"]
    if name == "open_app":
        match = re.fullmatch(r"(?:open(?: up)?|launch|switch to) (?:the )?(.+?)(?: app)?", command_words(speech))
        return bool(match and match[1] in app_names(args["app"]) and local_permission(
            name, args, speech, prior_urls=(), prior_file=None))
    if name == "revise_text" and args["text"] == "":
        target = {
            "@selection": r"(?:the )?(?:selection|(?:selected|highlighted) text)",
            "@sentence": r"(?:this|the current) sentence",
            "@here": r"(?:this|the current) sentence",
        }.get(args["expected"])
        return bool(target and re.fullmatch(rf"(?:delete|remove|erase|clear) {target}", command_words(speech)))
    return name == "tab_action" and args["operation"] == "new" and local_permission(
        name, args, speech, prior_urls=(), prior_file=None)


def confirmation(speech, tool):
    """Recognize a standalone affirmative for the one confirmed target."""
    phrase = command_words(speech)
    if phrase in {"yes", "yeah", "yep", "sure", "go ahead", "do it", "yes go ahead", "yes do it",
                  "haan", "han", "haa", "hae", "hyan"} or speech.strip(" .!?,।").casefold() in {"হ্যাঁ", "हाँ", "हां", "হাঁ"}:
        return True
    action = re.sub(r"^(?:(?:yes|yeah|yep|sure) |go ahead and )", "", phrase)
    return action in {"press_enter": {"send it", "press enter", "bhej do", "pathiye dao"},
                      "confirm_click": {"click it"},
                      "confirm_recycle": {"recycle it", "move it to the recycle bin"},
                      "confirm_agent_task": {"run it", "run the task"}}.get(tool, ())


def explicit_draft_submit(speech):
    return bool(re.fullmatch(
        r"(?:press|hit) (?:the )?(?:enter|return)(?: key)?(?: to send(?: it| (?:the )?(?:draft|message))?)?"
        r"|send (?:it|this|that|(?:the|this|that) (?:draft|message))",
        command_words(speech)))


def advice_or_denial(speech):
    return bool(re.match(
        r"(?:(?:tell me |show me |explain )?how (?:do|can|would|should) (?:i|we)"
        r"|what happens if|can (?:i|we)|don t|dont|do not|never|not asking you to)\b",
        command_words(speech)))


def local_permission(name, args, speech, *, prior_urls, prior_file):
    """Scope desktop effects to the actual current speech, never page or model text."""
    said = lambda phrases: any(mentioned(word, speech) for word in phrases)
    if not speech:
        return False
    if advice_or_denial(speech):
        return name in {"get_weather", "search_web", "extract_page"}
    negated = re.search(r"\b(?:do not|don't|dont|never|not asking you to)\b", speech.casefold())
    if negated:
        if name in {"insert_text", "sticky_note"}:
            triggers = _WRITE if name == "insert_text" else (
                "note this", "make a note", "create a note", "new sticky note",
                "make a sticky note", "create a sticky note", "write a sticky note")
            trigger = re.search(r"(?:" + "|".join(re.escape(item) for item in triggers) + r")\b",
                                speech.casefold())
            if not (trigger and trigger.start() < negated.start()):
                return False
        else:
            return name in {"get_weather", "search_web", "extract_page"}
    if name == "look_at_screen":
        scope = screen_request(speech)
        return bool(scope and (args["target"] == "window" or args["target"] == scope))
    if name == "where_now":
        return bool(re.fullmatch(
            r"(?:tell me )?(?:where am i|what (?:app|application|window|browser) "
            r"(?:is (?:open|active|focused)|am i (?:in|using))|(?:which|what) window (?:has focus|is in front))",
            command_words(speech)))
    if name == "read_window":
        scope = command_words(speech)
        inspect = bool(re.match(
            r"^(?:read|inspect|list|show me|what|which)\b", scope))
        if not inspect or not said(("this window", "current window", "active window", "foreground window",
                                    "this page", "this app", "this document")):
            return False
        if args["detail"] == "controls":
            return True
        if not said(("read", "text", "contents")):
            return False
        return args["detail"] == "text" or (args["detail"] == "document" and said(
            ("whole", "entire", "full", "off screen", "below the fold")))
    if name == "act_in_app":
        operation = args.get("operation", "click")
        label = words(args["label"])
        if not label:
            return False
        phrase = command_words(speech)
        if operation in {"click", "pointer_click"}:
            return bool(re.fullmatch(
                rf"(?:click|press|select|tap) (?:on )?(?:the )?{re.escape(label)}(?: (?:button|link|menu item))?",
                phrase))
        if operation == "focus":
            return bool(re.fullmatch(
                rf"(?:focus|select|click|tap|go to|switch to) (?:on )?(?:the )?{re.escape(label)}"
                rf"(?: (?:field|box|input|search|search bar|editor|control))?",
                phrase))
        if operation == "point":
            return bool(re.fullmatch(
                rf"(?:point(?: (?:at|to))?|hover(?: over)?|move (?:the )?(?:mouse|pointer|cursor) to) "
                rf"(?:the )?{re.escape(label)}(?: (?:button|link|icon|control))?",
                phrase))
        return False
    if name == "click_visual":
        return said(("click", "tap", "press", "select", "open", "hit", "double click", "right click")) and bool(
            words(args.get("description", "")))
    if name == "press_shortcut":
        return (said(("press", "hit", "use", "open", "search", "find", "escape", "tab", "back", "shortcut",
                      "undo", "copy", "paste", "select all"))
                or mentioned(args["keys"].replace("+", " "), speech))
    if name == "prepare_agent_task":
        return bool(words(args.get("task", "")))
    if name == "confirm_agent_task":
        return words(speech) in {"confirm agent task", "confirm run"}
    if name == "switch_agent_model":
        return said(("switch", "change", "use", "set", "hydrogen", "carbon", "neon",
                     "agy", "antigravity", "gemini", "claude", "live", "effort", "low", "medium", "high"))
    if name == "run_desktop_task":
        return bool(words(args.get("task", "")))
    if name == "play_spotify":
        return bool(words(args.get("query", "")))
    if name == "save_recipe":
        return said(("save", "remember", "keep", "store")) and said(("workflow", "recipe", "steps", "routine", "macro"))
    if name == "run_recipe":
        return said(("run", "do", "replay", "repeat", "execute", "start")) and bool(words(args.get("name", "")))
    if name == "confirm_click":
        return words(speech) == "confirm click"
    if name == "press_enter":
        phrase = words(speech)
        if args["operation"] == "confirm":
            return phrase in {"confirm enter", "confirm send"}
        return args["operation"] == "prepare" and bool(re.search(
            r"(?:^|\b(?:and(?: then)?|then) )"
            r"(?:(?:press|hit) (?:the )?(?:enter|return)(?: key)?|send (?:it|this|(?:the|this) (?:draft|message)))"
            r"(?: to send(?: it| (?:the|this) (?:draft|message))?)?$", command_words(speech)))
    if name == "tab_action":
        app = args.get("app", "")
        aliases = app_names(app) if app else ()
        target = "|".join(re.escape(alias) for alias in aliases if alias)
        if app and not target:
            return False
        operation = {
            "new": r"(?:(?:open(?: up)?|create|add|make) )?(?:a |another )?new (?:browser )?tab",
            "next": r"(?:(?:go|switch|move) to )?(?:the |my )?next tab",
            "previous": r"(?:(?:go|switch|move) to )?(?:the |my )?(?:previous|prior) tab",
            "close": r"close (?:(?:the|my) )?(?:current |active |this )?tab",
            "reopen": r"(?:reopen|re open|restore) (?:the |my )?(?:last )?(?:closed )?tab",
        }.get(args["operation"])
        if not operation or (not app and mentioned("browser", speech)):
            return False
        opening = rf"(?:(?:open(?: up)?|launch|switch to) (?:{target}) (?:and(?: then)?|then) )?" if target else ""
        destination = rf"(?: (?:in|on|inside) (?:the |my )?(?:{target}))?" if target else ""
        return bool((not app or any(mentioned(alias, speech) for alias in aliases)) and re.fullmatch(
            rf"{opening}{operation}{destination}", command_words(speech)))
    if name == "list_windows":
        return said(("windows", "apps", "applications")) and said(("open", "running", "list", "show", "what", "which"))
    if name == "open_app":
        opening_clause = re.split(r"\b(?:and|then)\b", speech, maxsplit=1, flags=re.I)[0]
        if re.search(r"\b(?:tomorrow|later today|next week|in [\w -]+ (?:seconds?|minutes?|hours?)|at \d\d?:\d\d)\b",
                     opening_clause, re.I):
            return False
        app = words(args["app"])
        if app == "dia" and said(("opendi", "opendia")):
            return True
        return said(_OPEN) and said(app_names(app))
    if name == "switch_window":
        return said(_OPEN) and mentioned(args["title"], speech)
    if name == "close_window":
        label = words(args["name"])
        if label == "active":
            return said(("close", "exit", "quit")) and said(("this window", "that window", "current window",
                                                            "active window", "this app", "that app", "close it"))
        return said(("close", "exit", "quit", "band karo", "bondho koro", "बंद करो", "বন্ধ করো")) and said(
            (label, "note pad") if label == "notepad" else (label, "terminal") if label == "windows terminal" else (label,))
    if name == "list_browser_tabs":
        return said(("tab", "tabs", "टैब", "ট্যাব"))
    if name == "switch_browser_tab":
        return said(("switch", "go to", "open", "select", "activate")) and said(("tab", "tabs")) and mentioned(
            args["title"], speech)
    if name == "scroll_window":
        direction = args["direction"]
        if direction == "same":
            return said(("scroll",)) and said(("more", "again", "same direction")) and not said(("up", "down"))
        return direction in {"up", "down"} and said(("scroll",)) and mentioned(direction, speech)
    if name == "move_pointer":
        direction = args["direction"]
        if direction in POINTER_CORNERS:
            return spoken_pointer_corner(speech, standalone=True) == direction
        return (direction in {"left", "right", "up", "down", "center"}
                and pointer_matches_destination(speech, direction)
                and said(("move", "nudge", "put")) and said(("mouse", "pointer", "cursor"))
                and said(("center", "centre", "middle") if direction == "center" else (direction,)))
    if name == "pin_avatar":
        return (said(("pin", "unpin", "move", "put", "follow", "stick", "dock", "park",
                      "top left", "top right", "bottom left", "bottom right"))
                and said(("avatar", "poppy", "bubble", "companion", "corner", "follow", "cursor", "mouse")))
    if name == "open_page":
        url = public_url(args["url"])
        explicit = browser_address("open " + url) if url else None
        using_result = url in prior_urls and said(("result", "link", "source", "page"))
        return bool(url and said(_OPEN) and (using_result or explicit and (
            url in speech or (urlsplit(url).path in {"", "/"} and mentioned(urlsplit(url).hostname, speech.replace(" dot ", "."))))))
    if name == "open_file":
        return bool(prior_file and args["file_id"] == prior_file[0] and said(_OPEN)
                    and said(("find", "file", "downloads", "documents", "open it")))
    if name == "find_file":
        return said(("find", "file", "downloads", "documents")) and mentioned(args["name"].lstrip("."), speech)
    if name == "prepare_recycle":
        return (said(("delete", "recycle", "trash", "move to recycle bin", "remove"))
                and mentioned(args["folder"], speech) and mentioned(args["name"], speech.replace(" dot ", ".")))
    if name == "confirm_recycle":
        return words(speech) in {"confirm recycle", "yes recycle it"}
    if name == "insert_text":
        return said(_WRITE)
    if name == "revise_text":
        if said(("recycle", "downloads", "file", "folder")) and not said(
                ("sentence", "word", "paragraph", "line", "text", "selection")):
            return False
        if args.get("expected") == "@document" and not said(
                ("everything", "all text", "all the text", "whole document", "entire document", "clear this document")):
            return False
        return said(_REVISE)
    if name == "undo_edit":
        return said(("undo", "revert", "take that back"))
    if name == "poppy_tab":
        return said((*_OPEN, "show", "go to", "take me to")) and mentioned(args["tab"], speech)
    if name == "focus_timer":
        operation = args["operation"]
        return operation in {"status", "start", "pause", "resume", "reset", "skip"} and said(("timer", "focus")) and (
            operation == "status" or mentioned(operation, speech))
    if name == "system_volume":
        operation = args["operation"]
        app = words(args.get("app", ""))
        if "app" in args and not app:
            return False
        control = (rf"{re.escape(app)}(?:'s|’s)? volume" if app else r"(?:volume|sound|audio)")
        if operation == "set":
            return spoken_level(args.get("level"), speech, control)
        if operation == "adjust":
            level = args.get("level", "")
            if not re.fullmatch(r"[+-](?:[1-9]|1[0-9]|20)", level):
                return False
            if app and not mentioned(app, speech):
                return False
            if not said(("volume", "sound", "audio", "louder", "quieter", "softer")):
                return False
            up = said(("up", "raise", "increase", "louder", "higher", "turn up", "more"))
            down = said(("down", "lower", "decrease", "quieter", "softer", "turn down", "less"))
            if level.startswith("+") and (not up or down):
                return False
            if level.startswith("-") and (not down or up):
                return False
            digits = re.findall(r"\b\d+\b", speech)
            return not digits or (len(digits) == 1 and int(digits[0]) == abs(int(level)))
        if operation in {"mute", "unmute"}:
            target = (rf"{re.escape(app)}(?: s)?(?: volume| audio| sound)?" if app else
                      r"(?:(?:system|master|output|computer) )?(?:volume|audio|sound)")
            return bool(re.fullmatch(rf"(?:(?:poppy|please|(?:can|could|would) you) )*{operation} "
                                     rf"(?:(?:my|the) )?{target}(?: please)?", words(speech)))
        return operation == "status" and said(("volume", "sound", "system audio")) and (not app or mentioned(app, speech))
    if name == "system_brightness":
        return spoken_level(args.get("level"), speech, "brightness")
    if name == "sticky_note":
        return said(("note this", "make a note", "create a note", "new sticky note", "make a sticky note",
                     "create a sticky note", "write a sticky note")) and bool(args["text"].strip())
    if name == "screen_time":
        app = args.get("app")
        return ((said(("screen time",)) or (app and said(("how long", "time spent")) and said(("today",))))
                and not said(("yesterday", "last week", "last month")) and (not app or mentioned(app, speech)))
    if name == "calendar_today":
        return said(("today",)) and said(("calendar", "agenda", "events", "schedule"))
    if name == "clean_copied_link":
        return bool(re.fullmatch(r"(?:(?:please|(?:can|could|would) you) )*(?:clean (?:up )?the (?:copied|clipboard) link|"
                                 r"remove tracking (?:parameters )?from the (?:copied|clipboard) link)(?: please)?",
                                 words(speech)))
    if name == "current_track":
        return bool(re.search(r"\b(?:what|which|tell me|name)\b", words(speech))) and said(("playing", "song", "track"))
    if name == "media_playback":
        operation = args["operation"]
        source = args.get("source")
        if source and not mentioned(source, speech):
            return False
        if not source and said(("spotify", "youtube", "netflix", "apple music")):
            return False
        if operation in {"next", "previous"}:
            source_phrase = rf"(?: on {re.escape(words(source))})?" if source else ""
            return bool(re.fullmatch(
                rf"(?:(?:please|(?:can|could|would) you) )*(?:(?:skip|go) to |play )?(?:the )?"
                rf"{operation} (?:song|track){source_phrase}(?: please)?",
                words(speech)))
        return (operation in {"status", "play", "pause"} and (source or said(("music", "media", "video", "playback")))
                and (operation == "status" or mentioned(operation, speech)))
    if name == "end_session":
        return said(("hang up", "end session", "end the session", "stop listening", "goodbye", "bye poppy"))
    return name in {"get_weather", "search_web", "extract_page"}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _request(url, *, key="", payload=None):
    headers = {"Accept": "application/json", "User-Agent": "Poppy Live"}
    body = None
    if payload is not None:
        headers.update({"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        body = json.dumps(payload).encode()
    with build_opener(_NoRedirect()).open(Request(url, data=body, headers=headers), timeout=5) as response:
        raw = response.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024:
        raise ValueError("Provider response exceeded the allowed size.")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("Provider response was not a JSON object.")
    return result


def weather(city, unit, cancel):
    if unit not in {"celsius", "fahrenheit"}:
        return {"error": "unsupported_units"}
    cities = list(city_search_results(_request(city_search_url(city, count=5))).values())
    if not cities or cancel.is_set():
        return {"error": "location_not_found" if not cities else "cancelled"}
    if len(cities) > 1 and words(cities[0].city) == words(cities[1].city):
        if not any(mentioned(part, city) for part in (cities[0].region, cities[0].country)):
            return {"error": "ambiguous_location", "locations": [place.label for place in cities[:4]]}
    location = cities[0]
    url = "https://api.open-meteo.com/v1/forecast?" + urlencode({
        "latitude": location.latitude, "longitude": location.longitude, "timezone": "auto",
        "temperature_unit": unit, "forecast_days": 5,
        "current": "temperature_2m,weather_code,relative_humidity_2m,precipitation",
        "hourly": "precipitation_probability,temperature_2m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    })
    data = _request(url)
    current = data.get("current")
    if not isinstance(current, dict) or "temperature_2m" not in current:
        return {"error": "forecast_unavailable"}
    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    offset = next((i for i, value in enumerate(times) if value >= current["time"]), len(times))
    return {"location": location.label, "timezone": data.get("timezone"), "units": unit, "current": current,
            "hourly": {key: values[offset:offset + 24] for key, values in hourly.items() if isinstance(values, list)},
            "daily": data.get("daily"), "sources": [{"title": "Open-Meteo", "url": url}]}


class Research:
    """Per-session Tavily queries, caching only successful bounded results."""

    def __init__(self, key):
        self._key = key
        self._lock = Lock()
        self._cache = {}
        self._count = 0

    def call(self, name, args, cancel, prior_urls):
        extract = name == "extract_page"
        if extract:
            url = public_url(args["url"])
            if not url or url not in prior_urls:
                return {"error": "use_a_public_url_from_the_search_results"}
            payload = {"urls": [url], "extract_depth": "basic", "format": "text", "timeout": 4}
            if args.get("query"):
                payload.update(query=args["query"], chunks_per_source=2)
        else:
            payload = {"query": args["query"], "max_results": 5, "search_depth": "basic",
                       "auto_parameters": False, "include_raw_content": False}
            if domain := args.get("domain"):
                if not public_url("https://" + domain) or "/" in domain:
                    return {"error": "invalid_public_domain"}
                payload["include_domains"] = [domain]
        cache_key = name, tuple(sorted(args.items()))
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and now - cached[0] < 60:
                return cached[1]
            if self._count >= 25:
                return {"error": "session_search_limit"}
            self._count += 1
        if cancel.is_set():
            return {"error": "cancelled"}
        data = _request("https://api.tavily.com/" + ("extract" if extract else "search"), key=self._key, payload=payload)
        items = [{"url": public_url(item.get("url", "")),
                  "title": str(item.get("title") or item.get("url", ""))[:160],
                  "excerpt": str(item.get("raw_content" if extract else "content", ""))[:(4500 if extract else 750)]}
                 for item in data.get("results", [])[:5] if isinstance(item, dict)]
        found = [item for item in items if item["url"] and item["excerpt"]]
        if not found:
            return {"error": "no_public_results"}
        result = {"provider": "Tavily", "untrusted_sources": True, "sources": found}
        with self._lock:
            self._cache[cache_key] = now, result
        return result


def find_file(folder, name, cancel):
    if folder.casefold() not in {"downloads", "documents"} or any(char in name for char in "/\\:*?<>|\""):
        return None
    from win32com.shell import shell, shellcon

    known = shellcon.FOLDERID_Downloads if folder.casefold() == "downloads" else shellcon.FOLDERID_Documents
    root = Path(shell.SHGetKnownFolderPath(known, 0, None))
    if not root or not root.is_dir():
        return None
    name = name.casefold()
    found = []
    with os.scandir(root) as entries:
        for index, entry in enumerate(entries):
            if cancel.is_set():
                return None
            if index >= 2000:
                break
            if (Path(entry.name).suffix.casefold() in {
                    ".pdf", ".txt", ".md", ".rtf", ".png", ".jpg", ".jpeg", ".webp",
                    ".mp3", ".mp4", ".wav", ".docx", ".xlsx", ".pptx", ".csv", ".zip", ".json", ".py", ".log"}
                    and entry.is_file(follow_symlinks=False) and (entry.name.casefold().endswith(name) if name.startswith(".")
                                                                 else name in entry.name.casefold())):
                found.append((entry.stat(follow_symlinks=False).st_mtime_ns, entry.name))
    return root / max(found)[1] if found and not cancel.is_set() else None


def request_failure(error):
    if isinstance(error, HTTPError):
        return {401: "provider_key_rejected", 403: "provider_access_denied",
                429: "provider_rate_limited", 432: "provider_usage_limit"}.get(error.code, "provider_unavailable")
    return "network_unavailable" if isinstance(error, (URLError, TimeoutError)) else "tool_unavailable"
