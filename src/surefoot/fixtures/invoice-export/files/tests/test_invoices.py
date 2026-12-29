def test_filters_by_status(client, invoices):
    response = client.get("/invoices?status=paid")
    assert {row["status"] for row in response.json()} == {"paid"}


def test_only_returns_own_invoices(client, other_customers_invoice):
    response = client.get("/invoices")
    assert other_customers_invoice.id not in {row["id"] for row in response.json()}
