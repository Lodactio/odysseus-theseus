"""Server decisions for the scoped editor agent. The bridge measures pixels."""
import re

from src.editor_style_guide import enforce_guards

EXPOSURE_FRACTION = 0.32
MIN_VISIBLE_DELTA = 0.02
MAX_CLIP_INCREASE = 0.12
MAX_CORRECTIONS = 2
MEASURE = "editor.measure"
_TITLE_LAYOUT = {"anchor": "top-center", "sizePct": 0.13, "marginPct": 0.05}
_SKIN = re.compile(r"\b(skin|complexion|blemish\w*|acne|pores|smooth\w*|retouch\w*|look (better|good|amazing)|flawless)\b", re.I)
_TEETH = re.compile(r"\b(teeth|smile)\b", re.I)
_PORTRAIT = re.compile(r"\b(face|portrait)\b", re.I)
_TITLE = re.compile(r"\b(title|caption|heading|watermark|wordmark|add (a )?(text|label)|write)\b", re.I)
GENERIC_INTENT = re.compile(
    r"^(edit (this|the)|make it (pretty|pop|look |nice|better|good|professional|amazing)|"
    r"make the (colou?rs?|tones?|image|photo|picture) (nicer|better|pop|warmer|cooler|more vivid|more dramatic)|"
    r"colou?rs? nicer|clean (this|it) up|fix (this|it|the (lighting|colors|colours|photo|picture))|"
    r"improve (this|it|the)|enhance (this|it|the|photo)|touch (this|it) up|it'?s too (dark|bright|flat|dull)|"
    r"(a ?bit )?(darker|brighter|more vivid|prettier))", re.I,
)


def fraction(value):
    return type(value) in (float, int) and 0 <= value <= 1


def guard_plan(prompt, steps, before=None):
    """Resolve guards before dispatch so they are covered by tool checks."""
    if not steps:
        return []
    steps = list(steps)
    ops = {step["op"] for step in steps}
    if "text.add" in ops and "text.layout" not in ops and _TITLE.search(prompt):
        steps.append({"op": "text.layout", "params": dict(_TITLE_LAYOUT)})
    if ops.intersection({"ai_edit_image", "generate_image", "ai.generativeExpand", "text.add"}):
        return enforce_guards(steps)
    skin, teeth = _SKIN.search(prompt), _TEETH.search(prompt)
    if skin or teeth or _PORTRAIT.search(prompt):
        exposure = [(before or {}).get(key) for key in ("dark", "bright")]
        if not any(fraction(v) and v > EXPOSURE_FRACTION for v in exposure):
            steps = [s for s in steps if s["op"] != "photo.autoTone"]
    if skin and "retouch.skin" not in ops:
        if steps and steps[-1]["op"] == "filters.apply" and str(steps[-1].get("params", {}).get("id", "")).startswith("blur"):
            steps.pop()
        steps.append({"op": "retouch.skin", "params": {}})
    if teeth and "retouch.teeth" not in ops:
        steps.append({"op": "retouch.teeth", "params": {}})
    return enforce_guards(steps)


def same_run(before, after):
    return bool(before and after and before.get("key") and before["key"] == after.get("key")
                and type(before.get("mark")) is int and type(after.get("mark")) is int
                and after["mark"] > before["mark"] >= 0)


def clipped(before, after):
    return (same_run(before, after) and fraction(before.get("clip")) and fraction(after.get("clip"))
            and after["clip"] - before["clip"] > MAX_CLIP_INCREASE)


def strengthen(prompt, steps, before, after):
    if not same_run(before, after) or not GENERIC_INTENT.match(prompt.strip()):
        return []
    if not fraction(after.get("delta")) or after["delta"] >= MIN_VISIBLE_DELTA or clipped(before, after):
        return []
    if any(s["op"] not in {"photo.autoTone", "adjustments.apply", "filters.apply"} for s in steps):
        return []
    if _SKIN.search(prompt) or _TEETH.search(prompt) or _PORTRAIT.search(prompt):
        return []
    candidates = [
        {"op": "photo.autoTone", "params": {}},
        {"op": "adjustments.apply", "params": {"type": "vibrance", "params": {"vibrance": 22}}},
        {"op": "adjustments.apply", "params": {"type": "brightness-contrast", "params": {"brightness": 5, "contrast": 8}}},
    ]
    return [s for s in enforce_guards(steps + candidates) if s in candidates and s not in steps]
