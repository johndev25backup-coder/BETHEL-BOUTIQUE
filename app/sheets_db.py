"""PostgreSQL-backed compatibility store for the former worksheet records."""
from sqlalchemy import UniqueConstraint, select

from app.extensions import db


class StoredRecord(db.Model):
    __tablename__ = "app_records"
    __table_args__ = (
        UniqueConstraint("collection", "source_row", name="uq_app_records_source_row"),
    )

    id = db.Column(db.Integer, primary_key=True)
    collection = db.Column(db.String(80), nullable=False, index=True)
    data = db.Column(db.JSON, nullable=False)
    source_row = db.Column(db.Integer, nullable=True)


def _record_data(record):
    return dict(record.data) | {"_row_number": record.id}


def _commit():
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def find_record_by(worksheet_name, field, value):
    """Find one record by a case-insensitive email or exact normalized value."""
    records = db.session.scalars(
        select(StoredRecord)
        .where(StoredRecord.collection == worksheet_name)
        .order_by(StoredRecord.id)
    )
    target = str(value).strip()
    if field.lower() == "email":
        target = target.lower()
    for record in records:
        candidate = str(record.data.get(field, "")).strip()
        if field.lower() == "email":
            candidate = candidate.lower()
        if candidate == target:
            return _record_data(record)
    return None


def update_record_field(worksheet_name, row_number, field, value):
    record = db.session.get(StoredRecord, int(row_number))
    if not record or record.collection != worksheet_name:
        raise LookupError(f"Record {row_number} was not found in {worksheet_name}.")
    record.data = dict(record.data) | {field.lower(): value}
    _commit()


def ensure_headers(worksheet_name, required_headers):
    """Retained for route compatibility; PostgreSQL records require no headers."""
    return None, required_headers


def append_record(worksheet_name, record, required_headers=None):
    if not isinstance(record, dict):
        raise ValueError("record must be a mapping")
    stored = StoredRecord(collection=worksheet_name, data=dict(record))
    db.session.add(stored)
    db.session.flush()
    row_number = stored.id
    _commit()
    return row_number


def list_records(worksheet_name):
    records = db.session.scalars(
        select(StoredRecord)
        .where(StoredRecord.collection == worksheet_name)
        .order_by(StoredRecord.id)
    )
    return [_record_data(record) for record in records]


def update_record(worksheet_name, row_number, values):
    record = db.session.get(StoredRecord, int(row_number))
    if not record or record.collection != worksheet_name:
        raise LookupError(f"Record {row_number} was not found in {worksheet_name}.")
    record.data = dict(record.data) | {str(key).lower(): value for key, value in values.items()}
    _commit()


def delete_record(worksheet_name, row_number):
    record = db.session.get(StoredRecord, int(row_number))
    if not record or record.collection != worksheet_name:
        raise LookupError(f"Record {row_number} was not found in {worksheet_name}.")
    db.session.delete(record)
    _commit()
