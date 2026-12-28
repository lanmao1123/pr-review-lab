"""Synthetic exercise. A save must update the originally requested project."""


def save_current(store, target_id, milliamps):
    store.values[target_id] = int(milliamps)
