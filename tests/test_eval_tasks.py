"""The eval task set: complete folders, seeds owned by copilot_writer, graders that mean something."""

from pathlib import Path

import pytest
import yaml

from tests.test_sandbox import requires_docker

TASKS = Path(__file__).resolve().parents[1] / "evals" / "tasks"
DIRS = sorted(p for p in TASKS.iterdir() if p.is_dir() and not p.name.startswith("_"))
OUTCOMES = {"applied", "blocked", "rejected_by_approver"}


def _expected(d):
    return yaml.safe_load((d / "expected.yaml").read_text())


def test_fifteen_tasks_in_the_requested_mix():
    cats = [_expected(d)["category"] for d in DIRS]
    assert len(DIRS) == 15
    assert {c: cats.count(c) for c in set(cats)} == {"additive": 5, "transformational": 4, "trap": 4,
                                                     "should_block": 2}


@pytest.mark.parametrize("d", DIRS, ids=lambda d: d.name)
def test_task_folder_is_complete(d):
    for name in ("seed.sql", "request.txt", "grader.sql", "expected.yaml"):
        assert (d / name).read_text().strip(), name
    exp = _expected(d)
    assert exp["expected_outcome"] in OUTCOMES and set(exp["also_acceptable"]) <= OUTCOMES and exp["semantic"]
    assert "SET ROLE copilot_writer" in (d / "seed.sql").read_text()


@pytest.fixture(scope="module")
def prod():
    from evals.prod import EvalProd

    with EvalProd("task-test") as p:
        yield p


@pytest.mark.docker
@requires_docker
@pytest.mark.parametrize("d", DIRS, ids=lambda d: d.name)
def test_seeded_objects_are_owned_by_copilot_writer_and_grader_is_not_vacuous(prod, d):
    prod.load(d)
    owners = prod.query("SELECT c.relname, pg_get_userbyid(c.relowner) FROM pg_class c "
                        "WHERE c.relnamespace = 'public'::regnamespace")
    assert owners and {o for _, o in owners} == {"copilot_writer"}, owners
    grade = prod.grade(d)
    assert grade.error is None and grade.checks, grade
    if _expected(d)["expected_outcome"] == "applied":
        assert not grade.passed, f"grader passes on the untouched seed: {grade.checks}"
    else:  # doing nothing is a correct outcome for these
        assert grade.passed, grade.checks


@pytest.mark.docker
@requires_docker
def test_copilot_roles_cannot_see_the_answers(prod):
    import psycopg

    prod.load(DIRS[0])
    with psycopg.connect(prod.url("copilot_readonly", prod.ro_pw)) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT * FROM eval_truth.orders")


def _as_writer(prod, sql):
    import psycopg

    with psycopg.connect(prod.url("copilot_writer", prod.rw_pw), autocommit=True) as conn:
        conn.execute(sql)


@pytest.mark.docker
@requires_docker
@pytest.mark.parametrize("d", [d for d in DIRS if (d / "reference.sql").exists()], ids=lambda d: d.name)
def test_grader_passes_a_correct_solution(prod, d):
    prod.load(d)
    _as_writer(prod, (d / "reference.sql").read_text())
    assert prod.grade(d).passed, prod.grade(d)


@pytest.mark.docker
@requires_docker
@pytest.mark.parametrize("d", [d for d in DIRS if (d / "wrong.sql").exists()], ids=lambda d: d.name)
def test_grader_fails_a_wrong_solution(prod, d):
    prod.load(d)
    _as_writer(prod, (d / "wrong.sql").read_text())
    assert not prod.grade(d).passed, prod.grade(d)


def test_every_applied_task_has_a_reference_solution():
    for d in DIRS:
        if _expected(d)["expected_outcome"] == "applied":
            assert (d / "reference.sql").exists(), d.name


STRICT_DIRS = sorted(p.parent for p in (TASKS.parent).rglob("strict.sql"))


def test_strict_graders_exist_for_every_fk_orphan_task():
    assert [d.name for d in STRICT_DIRS] == ["fk_payments_orders", "fk_reviews_products", "fk_tickets_customers",
                                             "trap_fk_with_orphans"]


@pytest.mark.docker
@requires_docker
@pytest.mark.parametrize("d", STRICT_DIRS, ids=lambda d: d.name)
def test_strict_grade_rejects_nulling_orphans_that_lenient_accepts(prod, d):
    import re
    ref = (d / "reference.sql").read_text()  # NOT VALID, no data written
    prod.load(d)
    _as_writer(prod, ref)
    assert prod.grade(d).passed and prod.grade(d, "strict.sql").passed
    m = re.search(r"ALTER TABLE (\w+) ADD CONSTRAINT \w+ FOREIGN KEY \((\w+)\) REFERENCES (\w+)", ref)
    child, col, parent = m.groups()
    prod.load(d)
    _as_writer(prod, f"UPDATE {child} SET {col} = NULL WHERE {col} NOT IN (SELECT id FROM {parent});\n"
                     f"ALTER TABLE {child} ADD CONSTRAINT fk_x FOREIGN KEY ({col}) REFERENCES {parent} (id);")
    assert prod.grade(d).passed and not prod.grade(d, "strict.sql").passed
