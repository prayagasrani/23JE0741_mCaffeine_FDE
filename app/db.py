"""Database models. Money is stored as integer paise (BigInteger), never float."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer,
    String, Text, create_engine, event, func, text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from .config import settings

DRAFT, SUBMITTED, APPROVED, REJECTED = "DRAFT", "SUBMITTED", "APPROVED", "REJECTED"
STATUSES = (DRAFT, SUBMITTED, APPROVED, REJECTED)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), unique=True)
    full_name: Mapped[str] = mapped_column(String(128), nullable=False)
    # Supabase Auth user id (UUID). With AUTH_PROVIDER=supabase this is how a login is
    # linked to a row here; Supabase holds the password, this table holds the roles.
    auth_user_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    # Only used with AUTH_PROVIDER=local (offline dev/tests). Empty when Supabase owns the password.
    password_hash: Mapped[str | None] = mapped_column(String(128))
    is_creator: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_approver: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @property
    def role_label(self) -> str:
        roles = [r for r, on in (("Creator", self.is_creator), ("Approver", self.is_approver)) if on]
        return " + ".join(roles) or "No role"


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (
        CheckConstraint(f"status IN {STATUSES}", name="ck_po_status"),
        CheckConstraint("total_paise IS NULL OR total_paise >= 0", name="ck_po_total_nonneg"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # UNIQUE in the database itself: the final guard against duplicate POs, even
    # if two uploads race each other. NULL is allowed while a draft has no number yet.
    po_number: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    po_date: Mapped[date | None] = mapped_column(Date)
    vendor_name: Mapped[str | None] = mapped_column(String(255))
    total_paise: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=DRAFT, index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    pdf_key: Mapped[str | None] = mapped_column(String(255))
    pdf_filename: Mapped[str | None] = mapped_column(String(255))
    pdf_size: Mapped[int | None] = mapped_column(Integer)
    extraction_method: Mapped[str | None] = mapped_column(String(16))  # text_layer | ocr | none | manual
    extraction_message: Mapped[str | None] = mapped_column(Text)
    extraction_json: Mapped[str | None] = mapped_column(Text)  # raw machine output, kept for audit
    rejection_reason: Mapped[str | None] = mapped_column(Text)

    creator: Mapped[User] = relationship(foreign_keys=[created_by], lazy="joined")
    items: Mapped[list["LineItem"]] = relationship(
        back_populates="po", order_by="LineItem.position", cascade="all, delete-orphan")
    history: Mapped[list["ActionHistory"]] = relationship(
        back_populates="po", order_by="ActionHistory.id")


class LineItem(Base):
    __tablename__ = "line_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), nullable=False, index=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    sku: Mapped[str | None] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[int | None] = mapped_column(BigInteger)
    unit_price_paise: Mapped[int | None] = mapped_column(BigInteger)
    line_total_paise: Mapped[int | None] = mapped_column(BigInteger)
    po: Mapped[PurchaseOrder] = relationship(back_populates="items")


class ActionHistory(Base):
    """Append-only. No code path updates or deletes rows, and a DB trigger forbids it."""
    __tablename__ = "po_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), nullable=False, index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(16))
    to_status: Mapped[str | None] = mapped_column(String(16))
    remark: Mapped[str | None] = mapped_column(Text)
    # Server time from the database clock, not the browser or app server.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    po: Mapped[PurchaseOrder] = relationship(back_populates="history")
    actor: Mapped[User] = relationship(lazy="joined")


def _make_engine(url: str):
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        # prepare_threshold=None keeps psycopg working behind Supabase's PgBouncer pooler.
        kwargs["connect_args"] = {"connect_timeout": 5, "prepare_threshold": None}
        kwargs["pool_size"] = 5
        kwargs["max_overflow"] = 2
    eng = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _fk_on(dbapi_conn, _):  # SQLite ignores foreign keys unless asked
            dbapi_conn.execute("PRAGMA foreign_keys=ON")
    return eng


engine = _make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

_SQLITE_TRIGGERS = [
    """CREATE TRIGGER IF NOT EXISTS po_history_no_update BEFORE UPDATE ON po_history
       BEGIN SELECT RAISE(ABORT, 'po_history is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS po_history_no_delete BEFORE DELETE ON po_history
       BEGIN SELECT RAISE(ABORT, 'po_history is append-only'); END""",
]
_PG_TRIGGERS = [
    """CREATE OR REPLACE FUNCTION po_history_append_only() RETURNS trigger AS $$
       BEGIN RAISE EXCEPTION 'po_history is append-only'; END; $$ LANGUAGE plpgsql""",
    "DROP TRIGGER IF EXISTS po_history_no_change ON po_history",
    """CREATE TRIGGER po_history_no_change BEFORE UPDATE OR DELETE ON po_history
       FOR EACH ROW EXECUTE FUNCTION po_history_append_only()""",
]


def _upgrade_users_table(conn) -> None:
    """Tiny migration for databases created before Supabase Auth was added:
    add the email / auth_user_id columns if they are missing."""
    from sqlalchemy import inspect
    cols = {c["name"] for c in inspect(conn).get_columns("users")}
    for col, ddl in (("email", "VARCHAR(255)"), ("auth_user_id", "VARCHAR(64)")):
        if col not in cols:
            conn.execute(text(f"ALTER TABLE users ADD COLUMN {col} {ddl}"))
            conn.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS ux_users_{col} ON users ({col})"))
    if conn.dialect.name == "postgresql":
        conn.execute(text("ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL"))


def init_db(eng=None) -> None:
    eng = eng or engine
    Base.metadata.create_all(eng)
    triggers = _SQLITE_TRIGGERS if eng.dialect.name == "sqlite" else _PG_TRIGGERS
    with eng.begin() as conn:
        _upgrade_users_table(conn)
        for stmt in triggers:
            conn.execute(text(stmt))
