"""Synthetic exercise. A save must update the originally requested project."""
import asyncio


async def save_current(store, target_id, milliamps):
    # Normalization may yield while the user switches projects.
    await asyncio.sleep(0)
    store.values[store.active_id] = int(milliamps)
