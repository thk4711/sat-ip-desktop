"""Broadcast language identities, independent of the GUI and appliance policy."""
import re
from PySide6.QtCore import QCoreApplication, QLocale


def normalize_language(value):
    code = value.strip().lower() if isinstance(value, str) else ""
    if not re.fullmatch(r"[a-z]{2,3}", code) or code in ("und", "mis", "mul", "zxx"):
        return "und"
    # Qt's bundled ISO tables cover two-letter, terminology and bibliographic
    # aliases without depending on the host's locale or iso-codes installation.
    language = QLocale.codeToLanguage(code)
    canonical = QLocale.languageToCode(language, QLocale.LanguageCodeType.ISO639Part3)
    return canonical or code


def channel_languages(entry):
    # Pre-extension catalogues contained only channels with German audio.
    return set(entry.get("languages", ["deu"]))


def language_name(code):
    normalized = normalize_language(code)
    if normalized == "und":
        return QCoreApplication.translate("languages", "Unknown / unspecified")
    language = QLocale.codeToLanguage(normalized)
    return (QLocale.languageToString(language)
            if language not in (QLocale.Language.C, QLocale.Language.AnyLanguage) else normalized)


def language_counts(entries):
    counts = {}
    for entry in entries:
        for code in channel_languages(entry):
            counts[code] = counts.get(code, 0) + 1
    return counts
