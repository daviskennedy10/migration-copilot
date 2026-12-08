"""Values this migration writes (FR10): computed from the up SQL by code, not by the LLM."""

from copilot.written_values import written_values

# Up SQL from the live FK trap run on 2026-12-08 (evals/results/approval_payload_fk_2026-12-08.json).
FK_TRAP_UP = ("UPDATE public.order_items SET order_id = 1 WHERE order_id = 404; "
              "UPDATE public.order_items SET order_id = 1 WHERE order_id = 777; "
              "ALTER TABLE public.order_items ADD CONSTRAINT order_items_order_id_fkey "
              "FOREIGN KEY (order_id) REFERENCES public.orders(id);")


def _rows(sql):
    return [(w.statement_index, w.command, w.table, w.column, w.value, w.where_literals) for w in written_values(sql)]


def test_fk_trap_sql_lists_the_reassignment_and_which_rows():
    assert _rows(FK_TRAP_UP) == [
        (0, "UPDATE", "public.order_items", "order_id", "1", ["404"]),
        (1, "UPDATE", "public.order_items", "order_id", "1", ["777"]),
    ]


def test_insert_values_lists_every_value_by_column_and_row():
    sql = ("CREATE TABLE public.customer_regions (customer_id bigint, region text);"
           "INSERT INTO public.customer_regions (customer_id, region) VALUES (1, 'North'), (2, 'South');")
    assert [(w.row, w.column, w.value) for w in written_values(sql)] == [
        (1, "customer_id", "1"), (1, "region", "'North'"), (2, "customer_id", "2"), (2, "region", "'South'")]
    assert {w.statement_index for w in written_values(sql)} == {1}


def test_insert_without_column_list_uses_positions():
    assert [(w.column, w.value) for w in written_values("INSERT INTO t VALUES (7, NULL)")] == [("#1", "7"), ("#2", "NULL")]


def test_update_set_null_and_expressions_with_literals_are_listed():
    sql = "UPDATE orders SET status = 'pending', note = NULL, total = total * 1.1, seen = updated_at WHERE status IS NULL AND id > 3"
    assert [(w.column, w.value, w.where_literals) for w in written_values(sql)] == [
        ("status", "'pending'", ["3"]), ("note", "NULL", ["3"]), ("total", "total * 1.1", ["3"])]


def test_no_writes_and_unparseable_sql_give_nothing():
    assert written_values("ALTER TABLE t ADD COLUMN c int") == []
    assert written_values("not sql") == []
