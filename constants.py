"""Shared constants — single source of truth for role strings and UI snippets."""


class Role:
    DEV      = "dev"
    ADMIN    = "admin"
    CHAIRMAN = "chairman"
    JURY     = "jury"

    LABELS: dict[str, str] = {
        DEV:      "Dasturchi",
        ADMIN:    "Kotib (Admin)",
        CHAIRMAN: "Hakamlar hay'ati raisi",
        JURY:     "Hakamlar hay'ati a'zosi",
    }

    # Immutable sets used for group membership checks.
    JURY_LIKE: frozenset[str] = frozenset({JURY, CHAIRMAN})
    STAFF: frozenset[str]     = frozenset({ADMIN, CHAIRMAN, JURY})
    ALL: frozenset[str]       = frozenset({DEV, ADMIN, CHAIRMAN, JURY})


CANCEL_HINT = ""
