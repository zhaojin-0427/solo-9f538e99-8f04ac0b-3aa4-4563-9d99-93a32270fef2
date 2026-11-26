"""Service layer: handover creation, sign / return / undo, point counts.

Access cost
-----------
* Sign / return / undo at order level: read + write the order row only.
* At box level: one box row plus its order row.
* At meal level: one box row, the order row, and the single meal row.
* Point counts: the order row (whole order) or one box + order row.

No operation scans all boxes or all meals, so the row-access count does not
grow with the number of boxes/meals in a handover.

Counting rules (implemented by the *effective* helpers below)
-------------------------------------------------------------
* A meal with an explicit record is counted from that record, regardless of
  order/box signs (单盒有记录时按单盒算).
* Otherwise, if the box or the whole order is signed, the meal counts as
  received (否则单或箱有签收就算收下).
* Everything else is unmarked (未点).

The counters stored on the rows are only aggregates of the explicit records
and of the signed-unrecorded remainder; the effective numbers returned to
callers add the signed remainder on top, so no per-meal scan is needed.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Box, Handover, MealResult
from .schemas import (
    ActionOut,
    BoxCountsOut,
    BoxCreate,
    HandoverCreate,
    HandoverOut,
    HandoverSummaryOut,
    MealOut,
    OrderCountsOut,
)

RECEIVED = "received"
RETURNED = "returned"


class ServiceError(Exception):
    """Base class for business errors mapped to HTTP responses."""

    status_code = 400


class NotFound(ServiceError):
    status_code = 404


class Invalid(ServiceError):
    status_code = 422


class Conflict(ServiceError):
    status_code = 409


# ---------------------------------------------------------------- creation
def create_handover(db: Session, data: HandoverCreate) -> Handover:
    """Create the order and its box records.  Nothing else."""
    if db.scalar(select(Handover.id).where(Handover.handover_no == data.handover_no)):
        raise Conflict(f"handover {data.handover_no} already exists")

    handover = Handover(
        handover_no=data.handover_no,
        signed=False,
        meal_total=0,
        explicit_received=0,
        explicit_returned=0,
        signed_boxes_unrecorded=0,
    )
    db.add(handover)
    db.flush()

    for spec in data.boxes:
        box = Box(
            handover_id=handover.id,
            box_code=spec.box_code,
            product_batch_no=spec.product_batch_no,
            box_no_start=spec.box_no_start,
            box_no_end=spec.box_no_end,
            meal_count=spec.meal_count,
            signed=False,
            explicit_received=0,
            explicit_returned=0,
        )
        _apply_box_meal_delta(handover, box.meal_count)
        db.add(box)

    db.flush()
    return handover


# ------------------------------------------------------------ lookups
def get_handover(db: Session, handover_no: str) -> Handover:
    handover = db.scalar(select(Handover).where(Handover.handover_no == handover_no))
    if handover is None:
        raise NotFound(f"handover {handover_no} not found")
    return handover


def get_box(db: Session, handover: Handover, box_code: str) -> Box:
    box = db.scalar(select(Box).where(
        Box.handover_id == handover.id, Box.box_code == box_code))
    if box is None:
        raise NotFound(f"box {box_code} not found in handover {handover.handover_no}")
    return box


def _check_meal_no(box: Box, box_no: int) -> None:
    if not (box.box_no_start <= box_no <= box.box_no_end):
        raise Invalid(
            f"box_no {box_no} outside {box.box_code} range "
            f"{box.box_no_start}..{box.box_no_end}")


def get_meal(db: Session, box: Box, box_no: int) -> MealResult:
    row = db.scalar(select(MealResult).where(
        MealResult.box_id == box.id, MealResult.box_no == box_no))
    if row is None:
        raise NotFound(
            f"no explicit result for {box.box_code} meal {box_no}")
    return row


# ---------------------------------------------------------- counter math
def _apply_box_meal_delta(handover: Handover, delta: int) -> None:
    handover.meal_total += delta


def _signed_unrecorded(box: Box) -> int:
    """Meals in this signed box not yet covered by explicit records."""
    return box.meal_count - box.explicit_received - box.explicit_returned


def _apply_explicit_delta(
    handover: Handover, box: Box, old: MealResult | None, new: str | None
) -> None:
    """Move one meal between explicit buckets, keeping box/order counters exact.

    ``old`` is the previous committed bucket (None = unrecorded), ``new`` is the
    new one (None = unrecorded).  A meal that was unrecorded contributes to the
    order's signed-unrecorded remainder exactly when its box was signed.
    """
    signed = box.signed
    removed_unrecorded = False
    added_unrecorded = False

    if old == RECEIVED:
        box.explicit_received -= 1
        handover.explicit_received -= 1
    elif old == RETURNED:
        box.explicit_returned -= 1
        handover.explicit_returned -= 1
    else:
        removed_unrecorded = signed

    if new == RECEIVED:
        box.explicit_received += 1
        handover.explicit_received += 1
    elif new == RETURNED:
        box.explicit_returned += 1
        handover.explicit_returned += 1
    else:
        added_unrecorded = signed

    if signed:
        handover.signed_boxes_unrecorded += int(added_unrecorded) - int(removed_unrecorded)


def _apply_box_sign_delta(handover: Handover, box: Box, signed_now: bool) -> None:
    """Update the order's signed-unrecorded remainder when a box sign toggles."""
    delta = _signed_unrecorded(box)
    if signed_now:
        handover.signed_boxes_unrecorded += delta
    else:
        handover.signed_boxes_unrecorded -= delta


# --------------------------------------------------------------- actions
def sign_order(db: Session, handover_no: str) -> ActionOut:
    handover = get_handover(db, handover_no)
    changed = not handover.signed
    if changed:
        handover.signed = True
        db.flush()
    return _action(handover, "order", changed=changed)


def undo_order(db: Session, handover_no: str) -> ActionOut:
    handover = get_handover(db, handover_no)
    changed = handover.signed
    if changed:
        handover.signed = False
        db.flush()
    return _action(handover, "order", changed=changed)


def sign_box(db: Session, handover_no: str, box_code: str) -> ActionOut:
    handover = get_handover(db, handover_no)
    box = get_box(db, handover, box_code)
    changed = not box.signed
    if changed:
        box.signed = True
        _apply_box_sign_delta(handover, box, signed_now=True)
        db.flush()
    return _action(handover, "box", box=box, changed=changed)


def undo_box(db: Session, handover_no: str, box_code: str) -> ActionOut:
    handover = get_handover(db, handover_no)
    box = get_box(db, handover, box_code)
    changed = box.signed
    if changed:
        box.signed = False
        _apply_box_sign_delta(handover, box, signed_now=False)
        db.flush()
    return _action(handover, "box", box=box, changed=changed)


def _record_meal(
    db: Session, handover_no: str, box_code: str, box_no: int, result: str
) -> ActionOut:
    handover = get_handover(db, handover_no)
    box = get_box(db, handover, box_code)
    _check_meal_no(box, box_no)

    row = db.scalar(select(MealResult).where(
        MealResult.box_id == box.id, MealResult.box_no == box_no))
    old = row.result if row is not None else None
    changed = old != result

    if changed:
        _apply_explicit_delta(handover, box, old, result)
        if row is None:
            row = MealResult(box_id=box.id, box_no=box_no, result=result)
            db.add(row)
        else:
            row.result = result
        db.flush()
    return _action(handover, "meal", box=box, box_no=box_no, changed=changed)


def receive_meal(db: Session, handover_no: str, box_code: str, box_no: int) -> ActionOut:
    return _record_meal(db, handover_no, box_code, box_no, RECEIVED)


def return_meal(db: Session, handover_no: str, box_code: str, box_no: int) -> ActionOut:
    return _record_meal(db, handover_no, box_code, box_no, RETURNED)


def undo_meal(db: Session, handover_no: str, box_code: str, box_no: int) -> ActionOut:
    """Undo a single-meal record, at the level it was registered."""
    handover = get_handover(db, handover_no)
    box = get_box(db, handover, box_code)
    row = get_meal(db, box, box_no)
    _apply_explicit_delta(handover, box, row.result, None)
    db.delete(row)
    db.flush()
    return _action(handover, "meal", box=box, box_no=box_no, changed=True)


# ----------------------------------------------------------- projections
def order_counts(handover: Handover) -> OrderCountsOut:
    return _order_counts(handover)


def _order_counts(handover: Handover) -> OrderCountsOut:
    returned = handover.explicit_returned
    if handover.signed:
        # every meal not explicitly returned counts as received
        received = handover.meal_total - returned
        unmarked = 0
    else:
        received = handover.explicit_received + handover.signed_boxes_unrecorded
        unmarked = handover.meal_total - received - returned
    return OrderCountsOut(
        handover_no=handover.handover_no,
        signed=handover.signed,
        meal_total=handover.meal_total,
        received=received,
        returned=returned,
        unmarked=unmarked,
        explicit_received=handover.explicit_received,
        explicit_returned=handover.explicit_returned,
    )


def _box_counts(handover: Handover, box: Box) -> BoxCountsOut:
    if box.signed or handover.signed:
        received = box.meal_count - box.explicit_returned
        unmarked = 0
        returned = box.explicit_returned
    else:
        received = box.explicit_received
        returned = box.explicit_returned
        unmarked = box.meal_count - received - returned
    return BoxCountsOut(
        handover_no=handover.handover_no,
        box_code=box.box_code,
        product_batch_no=box.product_batch_no,
        box_no_start=box.box_no_start,
        box_no_end=box.box_no_end,
        meal_count=box.meal_count,
        signed=box.signed,
        order_signed=handover.signed,
        received=received,
        returned=returned,
        unmarked=unmarked,
        explicit_received=box.explicit_received,
        explicit_returned=box.explicit_returned,
    )


def meal_for(db: Session, handover: Handover, box: Box, box_no: int) -> MealOut:
    row = db.scalar(select(MealResult).where(
        MealResult.box_id == box.id, MealResult.box_no == box_no))
    return meal_view(handover, box, box_no, row)


def meal_view(handover: Handover, box: Box, box_no: int, row: MealResult | None) -> MealOut:
    explicit = row is not None
    if row is not None:
        effective = row.result
    elif handover.signed or box.signed:
        effective = "received"  # type: ignore[assignment]
    else:
        effective = "unmarked"  # type: ignore[assignment]
    return MealOut(
        handover_no=handover.handover_no,
        box_code=box.box_code,
        box_no=box_no,
        explicit=explicit,
        recorded_result=row.result if row is not None else None,
        effective=effective,
    )


def _action(
    handover: Handover,
    level: str,
    box: Box | None = None,
    box_no: int | None = None,
    changed: bool = True,
) -> ActionOut:
    return ActionOut(
        handover_no=handover.handover_no,
        level=level,  # type: ignore[arg-type]
        box_code=box.box_code if box is not None else None,
        box_no=box_no,
        changed=changed,
        order=_order_counts(handover),
        box=_box_counts(handover, box) if box is not None else None,
    )


def handover_view(db: Session, handover: Handover) -> HandoverOut:
    boxes = list(db.scalars(
        select(Box).where(Box.handover_id == handover.id).order_by(Box.id)).all())
    return HandoverOut(
        handover_no=handover.handover_no,
        created_at=handover.created_at,
        signed=handover.signed,
        counts=_order_counts(handover),
        boxes=[_box_counts(handover, b) for b in boxes],
    )


def summary_view(handover: Handover) -> HandoverSummaryOut:
    counts = _order_counts(handover)
    return HandoverSummaryOut(
        handover_no=handover.handover_no,
        created_at=handover.created_at,
        signed=handover.signed,
        meal_total=counts.meal_total,
        received=counts.received,
        returned=counts.returned,
        unmarked=counts.unmarked,
    )


# ---------------------------------------------------------- self-check
def check_invariants(db: Session, handover_no: str) -> dict:
    """Verify stored counters against detail rows (diagnostic endpoint).

    This *does* scan for verification purposes; it is deliberately not on any
    hot path used by sign / return / undo / count endpoints.
    """
    handover = get_handover(db, handover_no)
    boxes = list(db.scalars(
        select(Box).where(Box.handover_id == handover.id).order_by(Box.id)).all())
    meals = list(db.scalars(
        select(MealResult).join(Box, MealResult.box_id == Box.id)
        .where(Box.handover_id == handover.id)).all())
    by_box: dict[int, list[MealResult]] = {}
    for m in meals:
        by_box.setdefault(m.box_id, []).append(m)

    problems: list[str] = []
    meal_total = 0
    explicit_received = 0
    explicit_returned = 0
    signed_remainder = 0
    for box in boxes:
        rows = by_box.get(box.id, [])
        got_recv = sum(1 for m in rows if m.result == RECEIVED)
        got_ret = sum(1 for m in rows if m.result == RETURNED)
        meal_total += box.meal_count
        explicit_received += got_recv
        explicit_returned += got_ret
        if (box.explicit_received, box.explicit_returned) != (got_recv, got_ret):
            problems.append(f"{box.box_code}: counters {box.explicit_received},"
                            f"{box.explicit_returned} != rows {got_recv},{got_ret}")
        for m in rows:
            if not (box.box_no_start <= m.box_no <= box.box_no_end):
                problems.append(f"{box.box_code}: meal {m.box_no} out of range")
        if box.signed:
            signed_remainder += box.meal_count - got_recv - got_ret

    if handover.meal_total != meal_total:
        problems.append(f"order.meal_total {handover.meal_total} != {meal_total}")
    if handover.explicit_received != explicit_received:
        problems.append(f"order.explicit_received {handover.explicit_received}"
                        f" != {explicit_received}")
    if handover.explicit_returned != explicit_returned:
        problems.append(f"order.explicit_returned {handover.explicit_returned}"
                        f" != {explicit_returned}")
    if handover.signed_boxes_unrecorded != signed_remainder:
        problems.append(f"order.signed_boxes_unrecorded "
                        f"{handover.signed_boxes_unrecorded} != {signed_remainder}")
    return {"handover_no": handover_no, "ok": not problems, "problems": problems}
