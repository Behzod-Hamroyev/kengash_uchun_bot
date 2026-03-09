"""Shared constants — single source of truth for role strings and UI snippets."""


class Role:
    DEV      = "dev"
    ADMIN    = "admin"
    CHAIRMAN = "chairman"
    JURY     = "jury"

    LABELS: dict[str, str] = {
        DEV:      "Dasturchi",
        ADMIN:    "Kotib (Admin)",
        CHAIRMAN: "Rais",
        JURY:     "Hakamlar hay'ati a'zosi",
    }

    # Immutable sets used for group membership checks.
    JURY_LIKE: frozenset[str] = frozenset({JURY, CHAIRMAN})
    STAFF: frozenset[str]     = frozenset({ADMIN, CHAIRMAN, JURY})
    ALL: frozenset[str]       = frozenset({DEV, ADMIN, CHAIRMAN, JURY})


# Appended to every multi-step FSM prompt so users know how to abort.
CANCEL_HINT = "\n\n<i>Bekor qilish: /cancel</i>"
