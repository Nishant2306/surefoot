from fastapi import APIRouter, Depends

from .auth import current_customer
from .service import InvoiceFilter, list_invoices

router = APIRouter()


@router.get("/invoices")
def get_invoices(
    filters: InvoiceFilter = Depends(),
    page: int = 1,
    customer=Depends(current_customer),
):
    return list_invoices(customer.id, filters, page=page)
