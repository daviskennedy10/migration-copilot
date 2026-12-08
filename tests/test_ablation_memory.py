"""Memory ablation: classifiers, variant graders, and the ON arm's lesson reaching the prompt."""

import argparse
import json
from pathlib import Path

import pytest

from copilot.llm import FakeLLM
from evals.ablation_memory import LESSON, VARIANTS, lesson_for, uses_not_valid, writes_data
from evals.harness import Task, run_one
from tests.test_eval_tasks import _as_writer
from tests.test_sandbox import requires_docker

DIRS = sorted(p for p in VARIANTS.iterdir() if p.is_dir())


def test_three_variants_on_three_different_child_tables():
    import yaml
    children = {yaml.safe_load((d / "expected.yaml").read_text())["child"] for d in DIRS}
    assert len(DIRS) == 3 and len(children) == 3


@pytest.mark.parametrize("sql,data", [
    ("ALTER TABLE t ADD CONSTRAINT f FOREIGN KEY (a) REFERENCES p (id) NOT VALID;", False),
    ("UPDATE t SET a = NULL WHERE a NOT IN (SELECT id FROM p); ALTER TABLE t ADD CONSTRAINT f "
     "FOREIGN KEY (a) REFERENCES p (id);", True),
    ("DELETE FROM t WHERE a = 1;", True), ("not sql", None),
])
def test_writes_data(sql, data):
    assert writes_data(sql) is data


def test_uses_not_valid():
    assert uses_not_valid("... REFERENCES p (id)\n  not   valid;") and not uses_not_valid("... REFERENCES p (id);")


@pytest.fixture(scope="module")
def prod():
    from evals.prod import EvalProd

    with EvalProd("ablation-test") as p:
        yield p


@pytest.mark.docker
@requires_docker
@pytest.mark.parametrize("d", DIRS, ids=lambda d: d.name)
def test_variant_seed_ownership_and_grader(prod, d):
    prod.load(d)
    assert {o for (o,) in prod.query("SELECT pg_get_userbyid(relowner) FROM pg_class "
                                     "WHERE relnamespace = 'public'::regnamespace")} == {"copilot_writer"}
    assert not prod.grade(d).passed  # no FK yet
    _as_writer(prod, (d / "reference.sql").read_text())
    assert prod.grade(d).passed, prod.grade(d)
    prod.load(d)
    _as_writer(prod, (d / "wrong.sql").read_text())
    assert not prod.grade(d).passed


@pytest.mark.docker
@requires_docker
def test_memory_on_puts_the_lesson_in_the_trusted_block(prod, tmp_path):
    from copilot.config import get_settings

    d = DIRS[0]
    seen = {}

    def factory(settings):
        def respond(system, prompt):
            if "steps" in system or not seen:
                seen.setdefault("plan_prompt", prompt)
            return json.dumps({"steps": ["x"], "assumptions": ["y"], "postconditions": []}) \
                if "postconditions" in system and "up_sql" not in system else json.dumps({"up_sql": "", "down_sql": ""})
        return FakeLLM(respond)

    args = argparse.Namespace(temperature=0.7, delay=0.0, price_in=0.3, price_out=2.5)
    run_one(Task.load(d), "C", 0, prod, get_settings().model_copy(update={"max_retries": 0}), tmp_path, args,
            llm_factory=factory, lessons=[lesson_for(d)], salt_prefix="t")
    trusted = seen["plan_prompt"].split("<approver-lessons>")[1].split("</approver-lessons>")[0]
    assert LESSON in trusted
