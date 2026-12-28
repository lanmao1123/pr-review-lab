"""Run with python3 exercise/verify.py to check the save across a project switch."""
import asyncio
import inspect
from types import SimpleNamespace
from project import save_current


async def scenario():
    store = SimpleNamespace(active_id="A", values={"A": 10, "B": 10})
    # Queue a UI switch on the first suspension point.
    asyncio.get_running_loop().call_soon(setattr, store, "active_id", "B")
    operation = save_current(store, "A", 12)
    if inspect.isawaitable(operation):
        await operation
    await asyncio.sleep(0)
    passed = store.active_id == "B" and store.values == {"A": 12, "B": 10}
    print(("PASS" if passed else "FAIL"), "active=" + store.active_id, store.values)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(scenario()))
