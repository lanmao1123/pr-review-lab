"""Synthetic checkout. One logical payment per order."""


def charge(gateway, order_id):
    retries = 3
    request_id = order_id
    for _ in range(retries + 1):
        try:
            return gateway(request_id)
        except TimeoutError:
            continue
    return "unknown"
