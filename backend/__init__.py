"""Next Deck backend package — sync machinery, stdlib only."""
import asyncio

import decky


def emit(loop, event, *args):
    """Fire one frontend event from the loop; dropped when unloading."""
    if loop.is_closed():
        return
    try:
        loop.create_task(decky.emit(event, *args))
    except RuntimeError:
        pass


async def in_executor(fn, *args):
    """Run one blocking call off the event loop: urllib blocks and the loop
    must not. The single executor call site — every blocking call goes here."""
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)
