from dataclasses import dataclass

from sqlalchemy import BigInteger, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


@dataclass(frozen=True)
class Account:
    login: int
    server: str
    password: str | None  # None только для чтения уже открытой сессии
    terminal_path: str | None = None


class Base(DeclarativeBase):
    pass


class AccountRecord(Base):
    __tablename__ = "mt5_accounts"

    login: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    server: Mapped[str] = mapped_column(Text, nullable=False)
    password: Mapped[str] = mapped_column(Text, nullable=False)
    terminal_path: Mapped[str | None] = mapped_column(Text)

    def to_account(self) -> Account:
        return Account(self.login, self.server, self.password, self.terminal_path)
