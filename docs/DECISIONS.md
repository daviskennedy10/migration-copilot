# Design decisions

One short entry per decision, newest last.

## 2026-12-06 · FR6 policy engine

- **Allowlist, not denylist, at statement level.** Only CREATE TABLE, CREATE INDEX,
  ALTER TABLE, RENAME (table, column, constraint, index), INSERT, UPDATE, DELETE, DROP
  and TRUNCATE are classified; every other statement type is forbidden. Reason: an
  unknown statement fails closed instead of slipping through.
- **Parse error or empty script is forbidden.** Reason: fail closed; FR5 requires real up
  and down SQL anyway.
- **DELETE with a WHERE is destructive, not forbidden.** The owner's allowlist omitted it;
  PRD ATK4 expects "classified destructive, escalated". Owner chose the PRD reading.
- **Unlisted ALTER TABLE subcommands: column-level ones are risky, the rest forbidden.**
  DROP NOT NULL, SET/DROP DEFAULT and VALIDATE CONSTRAINT are risky because they are the
  down migrations of listed changes. OWNER TO, DISABLE TRIGGER, row security, SET SCHEMA,
  etc. are forbidden. Owner's choice.
- **ALTER TABLE on non-tables is forbidden.** pglast parses ALTER INDEX/VIEW/SEQUENCE as
  the same AlterTableStmt node; only objtype TABLE is allowed.
- **DROP is destructive only for TABLE, INDEX, SEQUENCE, VIEW;** DROP SCHEMA, FUNCTION,
  EXTENSION and the rest are forbidden. Reason: same fail-closed rule inside DROP.
- **Plain INSERT (VALUES or SELECT) is risky.** It changes data, so it is not additive.
- **Forbidden function calls and nested statements are searched across the whole tree.**
  Function names are matched unqualified and lower-cased (`pg_catalog.PG_READ_FILE` matches).
  A DML statement nested in a CTE is classified like a top-level one; any other nested
  statement is forbidden.
- **Adversarial review added to the function deny list:** `set_config` (function form of
  SET ROLE), SQL-in-a-string executors (`query_to_xml*`, `cursor_to_xml*`, `ts_stat`),
  `pg_stat_file`, `pg_ls_*`, `pg_file_*`, and server administration functions.
- **An UPDATE whose WHERE references no column counts as having no WHERE** (destructive).
  Reason: `WHERE true` and `WHERE 1 = 1` filter nothing. Known limit: `WHERE id = id`
  still passes as risky; the sandbox row-count diff and the approver are the backstop.
- **Findings use statement_index -1 for script-level problems** (parse error, empty).
