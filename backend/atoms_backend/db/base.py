from sqlalchemy.orm import DeclarativeBase

from atoms_backend.db.meta import meta


class Base(DeclarativeBase):
    """Base for all models."""

    metadata = meta
