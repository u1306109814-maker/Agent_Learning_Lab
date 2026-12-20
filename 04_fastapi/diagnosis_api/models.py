from sqlalchemy import BigInteger, Boolean, Identity, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class DiagnosisTask(Base):
    __tablename__ = "diagnoses"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    device_id: Mapped[str] = mapped_column(String(64))
    question: Mapped[str] = mapped_column(String(500))
    timeout: Mapped[int] = mapped_column(Integer)
    enable_mcp: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(12), default="pending")
    result: Mapped[str | None] = mapped_column(Text)
