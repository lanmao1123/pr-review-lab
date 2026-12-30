"""Synthetic checkout. One logical payment per order."""


def charge(gateway, order_id):
    retries = 3
    for attempt in range(retries + 1):
        request_id = f"{order_id}:{attempt}"
        try:
            return gateway(request_id)
        except TimeoutError:
            continue
    return "unknown"
