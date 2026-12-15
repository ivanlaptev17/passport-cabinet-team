from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.active_org import ActiveOrgMiddleware
from app.api.main import api_router
from app.api.database.db import connect_to_db, close_db
from app.api.redis_client import connect_to_redis, close_redis

app = FastAPI()

# Выбранная организация из заголовка X-Organization-Id — см. app/api/active_org.py
app.add_middleware(ActiveOrgMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://192.168.150.44:8082",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.on_event("startup")
async def startup():
    await connect_to_db()
    await connect_to_redis()

@app.on_event("shutdown")
async def shutdown():
    await close_redis()
    await close_db()

app.include_router(api_router, prefix="")
