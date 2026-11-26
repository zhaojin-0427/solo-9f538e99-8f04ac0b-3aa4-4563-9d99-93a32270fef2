"""FastAPI application entrypoint."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from .database import init_db
from .routers import router


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="盒饭交接单系统",
    description=(
        "收货员开盒饭交接单：每箱登记箱码、已有成品批号与箱内连续盒号的首尾"
        "（两端都计入）。可整单或整箱签收，也可按箱码和盒号登记单盒收下或退回；"
        "单盒有记录时按单盒算，否则单或箱签收即算收下。签收、退回可在登记的那"
        "一级撤销；单和箱都可查收下、退回、未点的盒数。"
    ),
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(router)


@app.get("/", tags=["status"])
def root():
    return {"service": "meal-box-handover", "docs": "/docs"}


@app.get("/status", tags=["status"])
def status():
    return {"service": "meal-box-handover", "docs": "/docs"}
