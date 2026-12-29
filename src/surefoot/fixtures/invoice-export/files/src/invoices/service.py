from dataclasses import dataclass
from datetime import date

from .models import Invoice

PAGE_SIZE = 50


@dataclass
class InvoiceFilter:
    status: str | None = None
    issued_after: date | None = None
    issued_before: date | None = None


def list_invoices(customer_id: str, filters: InvoiceFilter, page: int = 1) -> list[Invoice]:
    query = Invoice.query.where(Invoice.customer_id == customer_id)
    if filters.status:
        query = query.where(Invoice.status == filters.status)
    if filters.issued_after:
        query = query.where(Invoice.issued_on >= filters.issued_after)
    if filters.issued_before:
        query = query.where(Invoice.issued_on < filters.issued_before)
    return query.order_by(Invoice.issued_on.desc()).page(page, PAGE_SIZE)
