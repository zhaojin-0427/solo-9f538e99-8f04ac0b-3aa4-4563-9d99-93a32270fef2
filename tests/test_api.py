"""End-to-end API tests for the meal-box handover system."""
from __future__ import annotations

import os
import sys
import tempfile

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    os.environ["DB_PATH"] = tmp.name
    for name in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
        del sys.modules[name]

    from app import database, main
    database.init_db()
    with TestClient(main.app) as c:
        yield c
    os.unlink(tmp.name)


H = "H1"


def _create(client, handover_no=H, boxes=None, expect=201):
    if boxes is None:
        boxes = [
            {"box_code": "B1", "product_batch_no": "P-1",
             "box_no_start": 1, "box_no_end": 3},
            {"box_code": "B2", "product_batch_no": "P-2",
             "box_no_start": 4, "box_no_end": 6},
        ]
    r = client.post("/handovers", json={"handover_no": handover_no, "boxes": boxes})
    assert r.status_code == expect, r.text
    return r.json()


def _order(client, h=H):
    r = client.get(f"/handovers/{h}/counts")
    assert r.status_code == 200, r.text
    return r.json()


def _box(client, code, h=H):
    r = client.get(f"/handovers/{h}/boxes/{code}/counts")
    assert r.status_code == 200, r.text
    return r.json()


def _meal(client, code, no, h=H):
    r = client.get(f"/handovers/{h}/boxes/{code}/meals/{no}")
    assert r.status_code == 200, r.text
    return r.json()


def _post(client, path, h=H, expect=200):
    r = client.post(f"/handovers/{h}{path}")
    assert r.status_code == expect, r.text
    return r.json()


def test_create_order_and_boxes_only(client):
    body = _create(client)
    assert body["signed"] is False
    assert body["counts"]["meal_total"] == 6
    assert body["counts"]["received"] == 0
    assert body["counts"]["returned"] == 0
    assert body["counts"]["unmarked"] == 6
    assert [b["box_code"] for b in body["boxes"]] == ["B1", "B2"]
    # continuous range, both ends inclusive
    assert body["boxes"][0]["box_no_start"] == 1
    assert body["boxes"][0]["box_no_end"] == 3
    assert body["boxes"][0]["meal_count"] == 3


def test_create_validation(client):
    _create(client, boxes=[], expect=422)
    _create(client, "BAD", boxes=[{
        "box_code": "B1", "product_batch_no": "P", "box_no_start": 5, "box_no_end": 4,
    }], expect=422)
    _create(client, "DUP", boxes=[
        {"box_code": "B1", "product_batch_no": "P", "box_no_start": 1, "box_no_end": 2},
        {"box_code": "B1", "product_batch_no": "P", "box_no_start": 3, "box_no_end": 4},
    ], expect=422)
    _create(client)
    _create(client, expect=409)  # duplicate handover_no
    r = client.post("/handovers", json={"handover_no": "NEW", "boxes": [
        {"box_code": "B9", "product_batch_no": "P", "box_no_start": 1, "box_no_end": 1}]})
    assert r.status_code == 201


def test_order_sign_and_undo(client):
    _create(client)
    body = _post(client, "/sign")
    assert body["level"] == "order" and body["changed"] is True
    assert body["order"]["received"] == 6
    assert body["order"]["unmarked"] == 0
    assert _box(client, "B1")["received"] == 3

    again = _post(client, "/sign")
    assert again["changed"] is False  # repeated sign counts once
    assert again["order"]["received"] == 6

    body = _post(client, "/undo-sign")
    assert body["changed"] is True
    assert _order(client)["received"] == 0
    assert _order(client)["unmarked"] == 6
    assert _box(client, "B1")["received"] == 0
    assert _post(client, "/undo-sign")["changed"] is False


def test_box_sign_and_undo(client):
    _create(client)
    body = _post(client, "/boxes/B1/sign")
    assert body["box"]["signed"] is True
    assert body["box"]["received"] == 3
    assert body["order"]["received"] == 3
    assert body["order"]["unmarked"] == 3
    assert _box(client, "B2")["received"] == 0

    assert _post(client, "/boxes/B1/sign")["changed"] is False
    assert _order(client)["received"] == 3

    _post(client, "/boxes/B1/undo-sign")
    assert _box(client, "B1")["received"] == 0
    assert _order(client)["received"] == 0


def test_single_meal_receive_and_return(client):
    _create(client)
    body = _post(client, "/boxes/B1/meals/2/receive")
    assert body["level"] == "meal" and body["changed"] is True
    assert _meal(client, "B1", 2)["effective"] == "received"
    assert _meal(client, "B1", 2)["explicit"] is True
    assert _box(client, "B1")["received"] == 1
    assert _box(client, "B1")["unmarked"] == 2
    assert _order(client)["received"] == 1

    # repeated same result counts once
    again = _post(client, "/boxes/B1/meals/2/receive")
    assert again["changed"] is False
    assert _box(client, "B1")["received"] == 1

    # changing result moves the bucket without double counting
    body = _post(client, "/boxes/B1/meals/2/return")
    assert body["changed"] is True
    assert _box(client, "B1")["received"] == 0
    assert _box(client, "B1")["returned"] == 1
    assert _order(client)["returned"] == 1
    assert _meal(client, "B1", 2)["effective"] == "returned"


def test_single_meal_overrides_box_and_order_sign(client):
    _create(client)
    _post(client, "/sign")
    _post(client, "/boxes/B1/meals/1/return")
    # explicit return wins over order/box sign
    assert _meal(client, "B1", 1)["effective"] == "returned"
    assert _meal(client, "B1", 2)["effective"] == "received"
    assert _order(client)["returned"] == 1
    assert _order(client)["received"] == 5
    assert _order(client)["unmarked"] == 0
    assert _box(client, "B1")["returned"] == 1
    assert _box(client, "B1")["received"] == 2

    # explicit receive wins even when nothing is signed
    _post(client, "/undo-sign")
    _post(client, "/boxes/B2/meals/5/receive")
    assert _meal(client, "B2", 5)["effective"] == "received"
    assert _meal(client, "B2", 4)["effective"] == "unmarked"
    assert _order(client)["received"] == 1
    assert _order(client)["returned"] == 1  # B1#1 still explicitly returned
    assert _order(client)["unmarked"] == 4


def test_undo_at_registered_level_only(client):
    _create(client)
    _post(client, "/sign")
    _post(client, "/boxes/B1/sign")
    _post(client, "/boxes/B1/meals/2/return")

    # meal undo clears only the meal record; box/order signs stay
    _post(client, "/boxes/B1/meals/2/undo")
    assert _meal(client, "B1", 2)["explicit"] is False
    assert _meal(client, "B1", 2)["effective"] == "received"
    assert _box(client, "B1")["signed"] is True
    assert _order(client)["signed"] is True
    assert _order(client)["returned"] == 0
    assert _order(client)["received"] == 6

    # undoing a meal with no record is 404
    _post(client, "/boxes/B1/meals/2/undo", expect=404)
    # undoing a box that is not signed changes nothing
    assert _post(client, "/boxes/B2/undo-sign")["changed"] is False
    assert _order(client)["received"] == 6


def test_order_sign_does_not_erase_box_sign_or_meal_records(client):
    _create(client)
    _post(client, "/boxes/B1/sign")
    _post(client, "/boxes/B2/meals/4/return")
    _post(client, "/sign")
    # box sign and meal record survive the order sign
    assert _box(client, "B1")["signed"] is True
    assert _meal(client, "B2", 4)["recorded_result"] == "returned"
    assert _order(client)["returned"] == 1
    assert _order(client)["received"] == 5
    # undoing the order sign restores the box's own effect only
    _post(client, "/undo-sign")
    assert _box(client, "B1")["received"] == 3
    assert _order(client)["received"] == 3
    assert _order(client)["returned"] == 1
    assert _order(client)["unmarked"] == 2


def test_meal_number_bounds_and_unknowns(client):
    _create(client)
    _post(client, "/boxes/B1/meals/0/receive", expect=422)
    _post(client, "/boxes/B1/meals/4/receive", expect=422)  # B1 is 1..3, B2 is 4..6
    _post(client, "/boxes/NOPE/meals/1/receive", expect=404)
    _post(client, "/boxes/NOPE/sign", expect=404)
    r = client.post("/handovers/NOPE/sign")
    assert r.status_code == 404


def test_failed_write_leaves_last_committed_state(client, monkeypatch):
    """If a write fails mid-way, the previous committed counts stay in force."""
    from app import database, service

    _create(client)
    _post(client, "/sign")
    before = _order(client)

    def boom(*_a, **_kw):
        raise RuntimeError("simulated failure after box flag set")

    monkeypatch.setattr(service, "_apply_box_sign_delta", boom)
    db = database.SessionLocal()
    try:
        database.begin_write(db)
        with pytest.raises(RuntimeError):
            service.sign_box(db, H, "B1")
        db.rollback()
    finally:
        db.close()
    monkeypatch.undo()

    # the box flag and the counters were rolled back together
    assert _order(client) == before
    assert _box(client, "B1")["signed"] is False
    assert _box(client, "B1")["received"] == 3  # from the order sign only
    assert client.get(f"/handovers/{H}/check").json()["ok"] is True


def test_counts_do_not_grow_with_box_count(client):
    """Row accesses for sign/counts must be independent of box/meal volume."""
    from sqlalchemy import event

    counts = {"statements": 0}

    from app import database

    def before_cursor_execute(conn, cursor, statement, parameters, context, many):
        counts["statements"] += 1

    event.listen(database.engine, "before_cursor_execute", before_cursor_execute)
    try:
        small = [{"box_code": f"S{i}", "product_batch_no": "P",
                  "box_no_start": i * 10 + 1, "box_no_end": i * 10 + 10} for i in range(2)]
        large = [{"box_code": f"L{i}", "product_batch_no": "P",
                  "box_no_start": i * 10 + 1, "box_no_end": i * 10 + 10} for i in range(200)]
        _create(client, "SMALL", small)
        _create(client, "LARGE", large)

        def measure(path, h):
            counts["statements"] = 0
            r = client.post(f"/handovers/{h}{path}")
            assert r.status_code == 200, r.text
            return counts["statements"]

        small_sign = measure("/sign", "SMALL")
        large_sign = measure("/sign", "LARGE")
        assert small_sign == large_sign

        def measure_get(url):
            counts["statements"] = 0
            r = client.get(url)
            assert r.status_code == 200, r.text
            return counts["statements"]

        assert measure_get("/handovers/SMALL/counts") == \
            measure_get("/handovers/LARGE/counts")
        assert measure_get("/handovers/LARGE/boxes/L7/counts") == \
            measure_get("/handovers/SMALL/boxes/S1/counts")
    finally:
        event.remove(database.engine, "before_cursor_execute", before_cursor_execute)
