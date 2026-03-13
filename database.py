"""Async database layer for CES Content Pipeline."""
import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy import text
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://quietimpact_user@localhost/qibrain")

engine = create_async_engine(DATABASE_URL, echo=False)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_session():
    async with async_session() as session:
        yield session


async def execute(query: str, params: dict = None):
    """Execute a query and return row count."""
    async with async_session() as session:
        result = await session.execute(text(query), params or {})
        await session.commit()
        return result.rowcount


async def fetch_all(query: str, params: dict = None):
    """Execute a query and return all rows as dicts."""
    async with async_session() as session:
        result = await session.execute(text(query), params or {})
        rows = result.mappings().all()
        return [dict(r) for r in rows]


async def fetch_one(query: str, params: dict = None):
    """Execute a query and return one row as dict."""
    async with async_session() as session:
        result = await session.execute(text(query), params or {})
        row = result.mappings().first()
        return dict(row) if row else None


async def insert_returning_id(query: str, params: dict = None):
    """Execute an INSERT ... RETURNING id and return the id."""
    async with async_session() as session:
        result = await session.execute(text(query), params or {})
        await session.commit()
        row = result.first()
        return row[0] if row else None
