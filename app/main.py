import sqlite3
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import db


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = db.get_connection()
    try:
        db.init_schema(conn)
    finally:
        conn.close()
    yield


app = FastAPI(title="bluestaq notes", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok"}
