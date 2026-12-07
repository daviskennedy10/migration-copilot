"""Function allowlist (FR6; guardrail layer 2).

A function call in migration SQL is allowed only if it is unqualified or
qualified with pg_catalog AND its exact name is listed here. Everything else,
including user-defined functions, is forbidden by default. The Generate prompt
imports this set so the model is told which functions it may use.

Add a name only when a normal migration or backfill needs it, and log why in
docs/DECISIONS.md.
"""

ALLOWED_FUNCTIONS: frozenset[str] = frozenset({
    # Owner's starting list.
    "now", "gen_random_uuid",
    "lower", "upper", "trim", "btrim", "length", "substring", "concat", "nullif",
    "abs", "round", "ceil", "floor",
    "to_char", "date_trunc", "age", "md5",
    "count", "min", "max", "sum",
    # Targets the parser generates for standard SQL syntax: TRIM(LEADING/TRAILING ...),
    # EXTRACT(...), x AT TIME ZONE z, POSITION(a IN b), x SIMILAR TO p.
    "ltrim", "rtrim", "extract", "timezone", "position", "similar_to_escape",
    # Common backfill helpers.
    "date_part", "replace", "split_part", "left", "right", "row_number",
})
