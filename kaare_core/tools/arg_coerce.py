"""Coerce tool-call arguments the model sends in a looser shape than the schema asks for."""

import json


def str_list(value, split_spaces: bool = False) -> list[str]:
    """An `array of string` argument as a clean list.

    The live serving stack hands the model's array over as a JSON *string* (`'["a", "b"]'`), not a
    list — every `note read` by `note_ids` since 2026-10-09 failed on that. Accepts a real list, a
    JSON array string, a Python-style list string (`"['a', 'b']"`) or a comma separated string.
    split_spaces: also split a plain string on whitespace (ids; never for keywords, which may hold
    several words). Anything else → [].
    """
    if isinstance(value, str):
        text = value.strip()
        parsed = None
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                text = text.strip("[]")
        if isinstance(parsed, list):
            value = parsed
        elif split_spaces:
            value = text.replace(",", " ").split()
        else:
            value = text.split(",")
    if not isinstance(value, list):
        return []
    out = []
    for v in value:
        s = str(v).strip().strip("'\"").strip()
        if s:
            out.append(s)
    return out
