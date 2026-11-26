"""ORM models: handover order, boxes of meals, and single-meal results.

Aggregate counters live on the box and order rows.  Every sign / return /
undo updates the touched detail row and the ancestor counters in one
transaction, so counts never require scanning boxes or meals.  Invariants
(maintained by :mod:`app.service`):

    box.explicit_received + box.explicit_returned <= box.meal_count
    order.meal_total           == sum of box.meal_count
    order.explicit_received    == sum of box.explicit_received
    order.explicit_returned    == sum of box.explicit_returned
    order.signed_boxes_unrecorded
        == sum over signed boxes of (meal_count - explicit_received
                                     - explicit_returned)
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Handover(Base):
    """A handover sheet (单) for one delivery of boxed meals."""

    __tablename__ = "handovers"

    id: Mapped[int] = mapped_column(primary_key=True)
    handover_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    # order-level sign (整单签收).  Undo only clears this flag.
    signed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # aggregate counters maintained incrementally (never recomputed by scan)
    meal_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    explicit_received: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    explicit_returned: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    signed_boxes_unrecorded: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    boxes: Mapped[list["Box"]] = relationship(
        back_populates="handover", cascade="all, delete-orphan", order_by="Box.id"
    )


class Box(Base):
    """One physical box: its code, finished-goods batch and meal-number range."""

    __tablename__ = "boxes"
    __table_args__ = (UniqueConstraint("handover_id", "box_code", name="uq_box_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    handover_id: Mapped[int] = mapped_column(
        ForeignKey("handovers.id", ondelete="CASCADE"), index=True
    )
    box_code: Mapped[str] = mapped_column(String(64), index=True)
    product_batch_no: Mapped[str] = mapped_column(String(128))
    # continuous meal numbers inside this box; both ends included
    box_no_start: Mapped[int] = mapped_column(Integer, nullable=False)
    box_no_end: Mapped[int] = mapped_column(Integer, nullable=False)
    meal_count: Mapped[int] = mapped_column(Integer, nullable=False)

    # box-level sign (整箱签收).  Independent of the order-level sign.
    signed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # aggregate counters for explicit single-meal results in this box
    explicit_received: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    explicit_returned: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    handover: Mapped[Handover] = relationship(back_populates="boxes")
    meals: Mapped[list["MealResult"]] = relationship(
        back_populates="box", cascade="all, delete-orphan"
    )


class MealResult(Base):
    """An explicit result for one meal box, level = 单盒."""

    __tablename__ = "meal_results"
    __table_args__ = (UniqueConstraint("box_id", "box_no", name="uq_meal_box_no"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    box_id: Mapped[int] = mapped_column(
        ForeignKey("boxes.id", ondelete="CASCADE"), index=True
    )
    box_no: Mapped[int] = mapped_column(Integer, nullable=False)
    result: Mapped[str] = mapped_column(String(16), nullable=False)  # received / returned
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    box: Mapped[Box] = relationship(back_populates="meals")
