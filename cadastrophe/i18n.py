"""UI translation keys use the French text; document data never uses this API."""
import json
from pathlib import Path


LANGUAGES = ("fr", "en")
_catalog = {}
_language = "fr"


def set_language(language):
    global _catalog, _language
    if language not in LANGUAGES:
        raise ValueError("Langue inconnue.")
    if language == _language:
        return
    _catalog = (json.loads((Path(__file__).with_name("translations") / "en.json").read_text(encoding="utf-8"))
                if language == "en" else {})
    _language = language


def current_language():
    return _language


def tr(source, *args, context=None):
    """Translate a display template, preserving positional format arguments."""
    if not isinstance(source, str):
        return source
    key = f"{context}|{source}" if context else source
    text = _catalog.get(key, _catalog.get(source, source))
    return text.format(*args) if args else text
