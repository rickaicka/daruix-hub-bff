def quotation_email(supplier, snapshot):
    registered = (supplier.email or "").strip()
    if registered:
        return registered
    return (snapshot.get("manual_email", snapshot.get("email")) or "").strip()


def bid_email(bid):
    for quote in bid.quotation.quotes:
        snapshot = quote["supplier"]
        if snapshot["id"] == bid.supplier_id:
            return quotation_email(bid.supplier, snapshot)
    return (bid.supplier.email or "").strip()
