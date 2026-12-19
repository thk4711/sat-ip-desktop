"""Application internationalization (Qt .ts/.qm translation loader and locale helpers)."""
from collections.abc import Mapping
import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import QCoreApplication, QLibraryInfo, QLocale, QTranslator

SUPPORTED_UI_LANGUAGES: tuple[str, ...] = ("system", "en", "de")
TRANSLATED_LANGUAGES: tuple[str, ...] = ("en", "de")
TRANSLATION_PREFIX = "satip_desktop"


def translations_directory() -> Path:
    return Path(__file__).resolve().parent / "translations"


def normalize_ui_language(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Invalid interface language")
    cleaned = value.strip().lower().replace("-", "_")
    if cleaned in ("", "system", "auto"):
        return "system"
    primary = cleaned.split("_", 1)[0]
    if primary in TRANSLATED_LANGUAGES:
        return primary
    raise ValueError(f"Unsupported interface language: {value}")


def resolve_ui_language(
    preference: str = "system",
    *,
    env: Mapping[str, str] | None = None,
    system_locale: QLocale | None = None,
) -> str:
    """Resolve the active UI language ('en' or 'de') from env, preference, or system locale."""
    source_env = os.environ if env is None else env
    override = source_env.get("SATIP_DESKTOP_LANGUAGE", "").strip()
    if override:
        try:
            normalized = normalize_ui_language(override)
            if normalized in TRANSLATED_LANGUAGES:
                return normalized
        except ValueError:
            pass
    if preference in TRANSLATED_LANGUAGES:
        return preference
    locale = system_locale if system_locale is not None else QLocale.system()
    candidates = list(locale.uiLanguages()) + [locale.name()]
    for tag in candidates:
        primary = tag.strip().lower().replace("-", "_").split("_", 1)[0]
        if primary in TRANSLATED_LANGUAGES:
            return primary
    return "en"


def remove_translations(app: QCoreApplication) -> None:
    """Remove any translators previously installed by this module."""
    existing = getattr(app, "_satip_translators", None)
    if isinstance(existing, list):
        for translator in existing:
            app.removeTranslator(translator)
    app._satip_translators = []  # type: ignore[attr-defined]
    app._satip_language = "en"  # type: ignore[attr-defined]


def install_translations(
    app: QCoreApplication,
    preference: str = "system",
    *,
    env: Mapping[str, str] | None = None,
    system_locale: QLocale | None = None,
    directory: Path | None = None,
) -> str:
    """Install Qt base and application translators for the resolved language."""
    remove_translations(app)
    language = resolve_ui_language(preference, env=env, system_locale=system_locale)
    if not isinstance(app, QCoreApplication):
        app._satip_language = language
        return language
    installed: list[QTranslator] = []

    qt_translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if qt_translations:
        qt_translator = QTranslator(app)
        if qt_translator.load(f"qtbase_{language}", qt_translations):
            app.installTranslator(qt_translator)
            installed.append(qt_translator)

    app_dir = directory if directory is not None else translations_directory()
    qm_path = app_dir / f"{TRANSLATION_PREFIX}_{language}.qm"
    if qm_path.is_file():
        app_translator = QTranslator(app)
        if app_translator.load(str(qm_path)):
            app.installTranslator(app_translator)
            installed.append(app_translator)

    app._satip_translators = installed  # type: ignore[attr-defined]
    app._satip_language = language  # type: ignore[attr-defined]
    return language


def active_ui_language(app: Any = None) -> str:
    target = app if app is not None else QCoreApplication.instance()
    if target is None:
        return "en"
    return str(getattr(target, "_satip_language", "en"))
