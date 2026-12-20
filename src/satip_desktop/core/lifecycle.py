"""Cancellation barriers for owned work that must finish before cleanup."""
import asyncio


async def complete[T](future: asyncio.Future[T]) -> T:
    """Defer even repeated caller cancellation until the owned work is done.

    Cancelling a to_thread task cannot stop its thread. Keeping that task alive
    also keeps its completion observable before rollback or another write.
    """
    cancelled = False
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            break  # Retrieve the owned exception below.
    if cancelled:
        if not future.cancelled():
            future.exception()
        raise asyncio.CancelledError
    return future.result()
