"""Sprachpakete. Jede Datei gehört zu einem Bereich, damit sich Änderungen nicht in die Quere kommen."""

from . import de_api, de_core, de_mcp, de_services

PACKS: dict[str, dict[str, str]] = {"de": {**de_core.DE, **de_services.DE, **de_api.DE, **de_mcp.DE}}
