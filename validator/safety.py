"""Static SQL safety checks.

We're never *executing* arbitrary SQL — patches always go through human
approval before reaching a warehouse. But before we even let a patch sit in
the approval queue we reject anything that looks dangerous:

  * DDL or DML that mutates real tables (DROP, TRUNCATE, DELETE w/o WHERE)
  * Suspicious comments hiding statements after `--` newlines
  * Multi-statement payloads (we expect a single SELECT-shaped model body)
  * Obvious injection sentinels (`xp_cmdshell`, `pg_sleep`, `sleep(`)

The check is opinionated and intentionally cautious. Callers should treat
it as a *gate* not a *guarantee*.
"""
from __future__ import annotations

import re

try:
    import sqlparse  # type: ignore
except Exception:  # pragma: no cover
    sqlparse = None  # type: ignore


DANGEROUS_STATEMENT_TYPES = {
    "DROP",
    "TRUNCATE",
    "ALTER",
    "GRANT",
    "REVOKE",
    "CREATE",  # CREATE OR REPLACE etc. — dbt handles this itself
}

DANGEROUS_TOKENS = [
    re.compile(r"\bxp_cmdshell\b", re.IGNORECASE),
    re.compile(r"\bpg_sleep\s*\(", re.IGNORECASE),
    re.compile(r"\bsleep\s*\(", re.IGNORECASE),
    re.compile(r"\bload_file\s*\(", re.IGNORECASE),
    re.compile(r"\binto\s+outfile\b", re.IGNORECASE),
    re.compile(r"\bcopy\s+\w+\s+from\s+program\b", re.IGNORECASE),
]

# DELETE without a WHERE clause is a wipe. UPDATE without WHERE same idea.
NAKED_DML = [
    re.compile(r"\bdelete\s+from\s+\w[\w\.]*\s*(;|$)", re.IGNORECASE),
    re.compile(r"\bupdate\s+\w[\w\.]*\s+set\b(?!.*\bwhere\b)", re.IGNORECASE | re.DOTALL),
]


def _strip_jinja(sql: str) -> str:
    """Remove dbt Jinja blocks so sqlparse / regexes don't trip on them."""
    sql = re.sub(r"\{\{.*?\}\}", " __dra_ref__ ", sql, flags=re.DOTALL)
    sql = re.sub(r"\{%.*?%\}", " ", sql, flags=re.DOTALL)
    return sql


def safety_check(sql: str) -> dict:
    """Return a structured report: ``{"safe": bool, "issues": [..], "stats": {...}}``."""
    issues: list[str] = []
    stripped = _strip_jinja(sql or "")

    # 1. Dangerous tokens
    for pattern in DANGEROUS_TOKENS:
        if pattern.search(stripped):
            issues.append(f"dangerous_token:{pattern.pattern}")

    # 2. Naked DML (no WHERE)
    for pattern in NAKED_DML:
        if pattern.search(stripped):
            issues.append(f"naked_dml:{pattern.pattern}")

    # 3. Multi-statement / dangerous statement types (via sqlparse if available)
    n_statements = 0
    types_seen: list[str] = []
    if sqlparse is not None:
        statements = [s for s in sqlparse.parse(stripped) if str(s).strip()]
        n_statements = len(statements)
        for stmt in statements:
            t = (stmt.get_type() or "").upper()
            types_seen.append(t)
            if t in DANGEROUS_STATEMENT_TYPES:
                issues.append(f"dangerous_statement:{t}")
        if n_statements > 1:
            # Two or more statements after stripping Jinja → suspicious.
            issues.append(f"multi_statement:{n_statements}")
    else:
        # Coarse fallback if sqlparse isn't installed.
        n_statements = len([s for s in stripped.split(";") if s.strip()])
        if n_statements > 1:
            issues.append(f"multi_statement:{n_statements}")
        for t in DANGEROUS_STATEMENT_TYPES:
            if re.search(rf"\b{t}\b", stripped, re.IGNORECASE):
                issues.append(f"dangerous_statement:{t}")
                types_seen.append(t)

    return {
        "safe": len(issues) == 0,
        "issues": issues,
        "stats": {
            "n_statements": n_statements,
            "types_seen": types_seen,
            "length": len(sql or ""),
        },
    }
