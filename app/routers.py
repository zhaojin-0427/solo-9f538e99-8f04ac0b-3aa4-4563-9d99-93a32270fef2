"""FastAPI routes for the meal-box handover system.

Every write endpoint runs in a serialized ``BEGIN IMMEDIATE`` transaction:
the detail row and the ancestor counters are committed together, so a
concurrent operation either happens entirely or not at all.  Reads open a
snapshot transaction for one consistent view.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import service
from .database import begin_read, begin_write, get_db
from .models import Handover
from .schemas import (
    ActionOut,
    BoxCountsOut,
    HandoverCreate,
    HandoverOut,
    HandoverSummaryOut,
    MealOut,
    OrderCountsOut,
)
from .service import ServiceError

router = APIRouter()


def _fail(exc: ServiceError) -> HTTPException:
    return HTTPException(exc.status_code, str(exc))


# ------------------------------------------------------------- creation
@router.post("/handovers", response_model=HandoverOut, status_code=201, tags=["handover"])
def create_handover(data: HandoverCreate, db: Session = Depends(get_db)):
    """Create a handover order and its box records only (no sign-off)."""
    begin_write(db)
    try:
        handover = service.create_handover(db, data)
        db.commit()
    except ServiceError as exc:
        db.rollback()
        raise _fail(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "handover or box code already exists")
    return service.handover_view(db, handover)


@router.get("/handovers", response_model=list[HandoverSummaryOut], tags=["handover"])
def list_handovers(db: Session = Depends(get_db)):
    begin_read(db)
    rows = list(db.scalars(select(Handover).order_by(Handover.id)).all())
    return [service.summary_view(h) for h in rows]


@router.get("/handovers/{handover_no}", response_model=HandoverOut, tags=["handover"])
def get_handover(handover_no: str, db: Session = Depends(get_db)):
    begin_read(db)
    try:
        handover = service.get_handover(db, handover_no)
    except ServiceError as exc:
        raise _fail(exc)
    return service.handover_view(db, handover)


@router.get("/handovers/{handover_no}/check", tags=["diagnostics"])
def check_handover(handover_no: str, db: Session = Depends(get_db)):
    """Verify stored counters against the detail rows (diagnostic only)."""
    begin_read(db)
    try:
        return service.check_invariants(db, handover_no)
    except ServiceError as exc:
        raise _fail(exc)


# ------------------------------------------------------------ order level
@router.post("/handovers/{handover_no}/sign", response_model=ActionOut, tags=["order"])
def sign_order(handover_no: str, db: Session = Depends(get_db)):
    return _write(db, service.sign_order, handover_no)


@router.post("/handovers/{handover_no}/undo-sign", response_model=ActionOut, tags=["order"])
def undo_order(handover_no: str, db: Session = Depends(get_db)):
    return _write(db, service.undo_order, handover_no)


@router.get("/handovers/{handover_no}/counts", response_model=OrderCountsOut, tags=["order"])
def order_counts(handover_no: str, db: Session = Depends(get_db)):
    begin_read(db)
    try:
        handover = service.get_handover(db, handover_no)
    except ServiceError as exc:
        raise _fail(exc)
    return service.order_counts(handover)


# -------------------------------------------------------------- box level
@router.post("/handovers/{handover_no}/boxes/{box_code}/sign",
             response_model=ActionOut, tags=["box"])
def sign_box(handover_no: str, box_code: str, db: Session = Depends(get_db)):
    return _write(db, service.sign_box, handover_no, box_code)


@router.post("/handovers/{handover_no}/boxes/{box_code}/undo-sign",
             response_model=ActionOut, tags=["box"])
def undo_box(handover_no: str, box_code: str, db: Session = Depends(get_db)):
    return _write(db, service.undo_box, handover_no, box_code)


@router.get("/handovers/{handover_no}/boxes/{box_code}/counts",
            response_model=BoxCountsOut, tags=["box"])
def box_counts(handover_no: str, box_code: str, db: Session = Depends(get_db)):
    begin_read(db)
    try:
        handover = service.get_handover(db, handover_no)
        box = service.get_box(db, handover, box_code)
    except ServiceError as exc:
        raise _fail(exc)
    return service._box_counts(handover, box)


# ------------------------------------------------------------- meal level
@router.get("/handovers/{handover_no}/boxes/{box_code}/meals/{box_no}",
            response_model=MealOut, tags=["meal"])
def get_meal(handover_no: str, box_code: str, box_no: int, db: Session = Depends(get_db)):
    """Effective result of one meal box (explicit record, else sign state)."""
    begin_read(db)
    try:
        handover = service.get_handover(db, handover_no)
        box = service.get_box(db, handover, box_code)
        service._check_meal_no(box, box_no)
    except ServiceError as exc:
        raise _fail(exc)
    return service.meal_for(db, handover, box, box_no)


@router.post("/handovers/{handover_no}/boxes/{box_code}/meals/{box_no}/receive",
             response_model=ActionOut, tags=["meal"])
def receive_meal(handover_no: str, box_code: str, box_no: int,
                 db: Session = Depends(get_db)):
    return _write(db, service.receive_meal, handover_no, box_code, box_no)


@router.post("/handovers/{handover_no}/boxes/{box_code}/meals/{box_no}/return",
             response_model=ActionOut, tags=["meal"])
def return_meal(handover_no: str, box_code: str, box_no: int,
                db: Session = Depends(get_db)):
    return _write(db, service.return_meal, handover_no, box_code, box_no)


@router.post("/handovers/{handover_no}/boxes/{box_code}/meals/{box_no}/undo",
             response_model=ActionOut, tags=["meal"])
def undo_meal(handover_no: str, box_code: str, box_no: int,
              db: Session = Depends(get_db)):
    return _write(db, service.undo_meal, handover_no, box_code, box_no)


# ---------------------------------------------------------------- helpers
def _write(db: Session, fn, *args) -> ActionOut:
    begin_write(db)
    try:
        result = fn(db, *args)
        db.commit()
    except ServiceError as exc:
        db.rollback()
        raise _fail(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "conflicting concurrent update")
    return result
