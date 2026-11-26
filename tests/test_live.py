"""Live-server tests: concurrency and durability across a restart.

These start a real uvicorn process against a temp SQLite file, so they exercise
the actual BEGIN IMMEDIATE serialization and WAL durability rather than a
TestClient.  They need the ``uvicorn``/``httpx`` dependencies (already in
requirements for the service and tests).
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(base: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(base + "/status", timeout=1)
            return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


@pytest.fixture()
def live():
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, DB_PATH=tmp.name)
    env["PYTHONPATH"] = os.pathsep.join(
        [p for p in sys.path if p and os.path.isdir(p)] + [os.getcwd()])

    def start():
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            env=env, cwd=os.getcwd(),
        )
        _wait_ready(base)
        return proc

    proc = start()
    try:
        yield base, tmp.name, start, proc
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(tmp.name + suffix)
            except FileNotFoundError:
                pass


def _create(base, handover_no="H", boxes=6, meals=5):
    body = {"handover_no": handover_no, "boxes": [
        {"box_code": f"B{i}", "product_batch_no": f"P{i}",
         "box_no_start": i * meals + 1, "box_no_end": i * meals + meals}
        for i in range(boxes)
    ]}
    with httpx.Client(base_url=base) as c:
        r = c.post("/handovers", json=body)
        assert r.status_code == 201, r.text


def _check(base, handover_no="H"):
    with httpx.Client(base_url=base) as c:
        r = c.get(f"/handovers/{handover_no}/check")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True, body


def test_concurrent_returns_and_receives_are_exact(live):
    base, _db, _start, _ = live
    _create(base)

    # 200 concurrent explicit results, many hitting the same meals repeatedly
    jobs = []
    for i in range(200):
        box = f"B{i % 6}"
        meal = (i % 5) + 1 + (i % 6) * 5
        action = "return" if i % 3 else "receive"
        jobs.append((box, meal, action))

    def hit(job):
        box, meal, action = job
        with httpx.Client(base_url=base, timeout=30) as c:
            r = c.post(f"/handovers/H/boxes/{box}/meals/{meal}/{action}")
            assert r.status_code == 200, r.text
            return r.json()

    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(hit, jobs))

    # a repeated result never moved a counter twice: last result per meal wins
    expected: dict[tuple[str, int], str] = {}
    for box, meal, action in jobs:
        expected[(box, meal)] = "returned" if action == "return" else "received"

    with httpx.Client(base_url=base) as c:
        counts = c.get("/handovers/H/counts").json()
        assert counts["returned"] == sum(
            1 for v in expected.values() if v == "returned")
        assert counts["received"] == sum(
            1 for v in expected.values() if v == "received")
        assert counts["unmarked"] == 30 - len(expected)
        assert counts["meal_total"] == 30
        # every response saw a consistent snapshot
        for body in results:
            o = body["order"]
            assert o["received"] + o["returned"] + o["unmarked"] == o["meal_total"]
    _check(base)


def test_concurrent_sign_box_and_meal(live):
    base, _db, _start, _ = live
    _create(base, boxes=4, meals=3)

    jobs = []
    for i in range(120):
        b = i % 4
        if i % 5 == 0:
            jobs.append(("sign", f"/handovers/H/boxes/B{b}/sign"))
        elif i % 7 == 0:
            jobs.append(("undo", f"/handovers/H/boxes/B{b}/undo-sign"))
        elif i % 2 == 0:
            jobs.append(("return", f"/handovers/H/boxes/B{b}/meals/{b * 3 + 1 + i % 3}/return"))
        else:
            jobs.append(("sign", "/handovers/H/sign"))

    def hit(job):
        _kind, path = job
        with httpx.Client(base_url=base, timeout=30) as c:
            r = c.post(path)
            assert r.status_code == 200, r.text
            return r.json()

    with ThreadPoolExecutor(max_workers=24) as pool:
        list(pool.map(hit, jobs))
    _check(base)


def test_result_survives_restart(live):
    base, _db, start, proc = live
    _create(base, boxes=2, meals=3)
    with httpx.Client(base_url=base) as c:
        assert c.post("/handovers/H/sign").status_code == 200
        assert c.post("/handovers/H/boxes/B0/meals/2/return").status_code == 200
        before = c.get("/handovers/H/counts").json()
        boxes_before = c.get("/handovers/H").json()["boxes"]
        meal_before = c.get("/handovers/H/boxes/B0/meals/2").json()

    proc.terminate()
    proc.wait(timeout=10)
    proc2 = start()
    try:
        with httpx.Client(base_url=base) as c:
            after = c.get("/handovers/H/counts").json()
            boxes_after = c.get("/handovers/H").json()["boxes"]
            meal_after = c.get("/handovers/H/boxes/B0/meals/2").json()
        assert after == before
        assert boxes_after == boxes_before
        assert meal_after == meal_before
        _check(base)
    finally:
        proc2.terminate()
        proc2.wait(timeout=10)


def test_concurrent_order_sign_and_box_sign_remain_consistent(live):
    base, _db, _start, _ = live
    _create(base, boxes=8, meals=4)

    def hit(i):
        path = ("/handovers/H/sign" if i % 2 else "/handovers/H/undo-sign") \
            if i % 3 else f"/handovers/H/boxes/B{i % 8}/sign"
        with httpx.Client(base_url=base, timeout=30) as c:
            r = c.post(path)
            assert r.status_code == 200, r.text
            return r.json()

    with ThreadPoolExecutor(max_workers=20) as pool:
        list(pool.map(hit, range(160)))
    _check(base)
