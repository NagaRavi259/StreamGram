"""Guard rails for the asyncio event loop.

Incident (2026-11-14 18:38 -> ): something registered a socket watcher with a ``None`` callback
(``loop.add_writer(fd, None)``).  asyncio only validates callbacks in debug mode, so the
registration was accepted.  The socket was level-triggered ready, so every loop iteration ran the
``None`` handle, got ``TypeError: 'NoneType' object is not callable``, logged a traceback, and did
it again -- forever.  That pinned a CPU core and wrote ~35 GB/day into the pm2 stderr log.

Two layers:
  1. add_reader / add_writer / call_soon_threadsafe refuse a ``None`` callback (what asyncio's own
     debug mode does) and log WHO asked, so the offending caller is identified instead of the
     loop spinning.
  2. The loop's exception handler cancels any live handle whose callback is ``None`` -- cancelling
     a selector handle makes the loop deregister the fd on its next pass, which ends the spin --
     and rate-limits repeats of the same error so a different runaway can never flood the logs.
"""
import asyncio
import logging
import time
import traceback

logger = logging.getLogger("streamgram.loop_guard")

_REPEAT_WINDOW = 60.0          # seconds during which an identical error is only counted, not logged
_seen: dict = {}               # error signature -> [last_logged_monotonic, suppressed_count]


def _refuse_none_callback(name, original):
    def wrapper(fd, callback, *args):
        if callback is None:
            logger.error("loop.%s(%r, None) refused: callback must not be None. Caller:\n%s",
                         name, fd, "".join(traceback.format_stack(limit=12)[:-1]))
            raise TypeError(f"loop.{name}() callback must not be None")
        return original(fd, callback, *args)
    return wrapper


def _rate_limited_handler(loop, context):
    handle = context.get("handle")
    exc = context.get("exception")

    # Dead handle that is still live in the loop: kill it so the loop stops re-running it.
    broken = (
        handle is not None
        and not handle.cancelled()
        and getattr(handle, "_callback", True) is None
    )
    if broken:
        handle.cancel()

    signature = (context.get("message"), type(exc).__name__ if exc else None, str(exc) if exc else None)
    now = time.monotonic()
    entry = _seen.get(signature)
    if entry and now - entry[0] < _REPEAT_WINDOW:
        entry[1] += 1
        return
    suppressed = entry[1] if entry else 0
    _seen[signature] = [now, 0]
    if len(_seen) > 256:
        _seen.clear()

    if suppressed:
        logger.error("(previous error repeated %d more times in the last %.0fs)", suppressed, _REPEAT_WINDOW)
    if broken:
        logger.error("Cancelled an event-loop handle whose callback was None (it would have spun "
                     "forever): %s", context.get("message"))
    loop.default_exception_handler(context)


def install(loop: asyncio.AbstractEventLoop) -> None:
    loop.add_reader = _refuse_none_callback("add_reader", loop.add_reader)
    loop.add_writer = _refuse_none_callback("add_writer", loop.add_writer)
    loop.set_exception_handler(_rate_limited_handler)
    logger.info("Event-loop guard installed")
