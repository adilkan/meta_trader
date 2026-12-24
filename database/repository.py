import os

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .models import Account, AccountRecord, Base


class AccountStore:
    def __init__(self, dsn: str | None = None):
        dsn = dsn or os.getenv("DATABASE_URL")
        if not dsn:
            raise ValueError("DATABASE_URL is required (PostgreSQL connection URL)")
        if dsn.startswith("postgresql://"):
            dsn = dsn.replace("postgresql://", "postgresql+psycopg://", 1)
        self.engine = create_async_engine(dsn, pool_pre_ping=True)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def init_schema(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def all(self) -> dict[int, Account]:
        async with self.sessions() as session:
            records = (await session.scalars(select(AccountRecord).order_by(AccountRecord.login))).all()
            return {record.login: record.to_account() for record in records}

    async def get(self, login: int) -> Account:
        async with self.sessions() as session:
            record = await session.get(AccountRecord, login)
            if record is None:
                raise ValueError(f"Unknown account: {login}")
            return record.to_account()

    async def add(self, account: Account) -> None:
        if account.login <= 0 or not account.server or not account.password:
            raise ValueError("Login, server and password are required")
        try:
            async with self.sessions() as session, session.begin():
                session.add(AccountRecord(
                    login=account.login,
                    server=account.server,
                    password=account.password,
                    terminal_path=account.terminal_path,
                ))
        except IntegrityError as exc:
            raise ValueError("Account already exists") from exc

    async def remove(self, login: int) -> None:
        async with self.sessions() as session, session.begin():
            record = await session.get(AccountRecord, login)
            if record is None:
                raise ValueError("Unknown account")
            await session.delete(record)

    async def close(self) -> None:
        await self.engine.dispose()
