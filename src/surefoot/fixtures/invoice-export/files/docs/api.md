# Invoices API

## GET /invoices

Returns the signed-in customer's invoices, newest first.

| Parameter | Type | Notes |
| --- | --- | --- |
| status | string | One of draft, open, paid, void |
| issued_after | date | Inclusive |
| issued_before | date | Exclusive |
| page | integer | Starts at 1 |

Responses are paginated with a fixed page size of 50.
Amounts are integers in the currency's minor unit (cents for USD).
