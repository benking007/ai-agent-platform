"""Single Control daemon. No public HTTP listener or frontend dependency."""
from __future__ import annotations

import asyncio
import os
import signal
import json
from pathlib import Path
import tempfile


async def serve():
    os.environ.setdefault("INVSTBOT_SERVICE_ROLE","control")
    if os.environ["INVSTBOT_SERVICE_ROLE"]!="control":
        raise RuntimeError("Control entrypoint requires INVSTBOT_SERVICE_ROLE=control")
    from .asgi import app
    stopped=asyncio.Event()
    loop=asyncio.get_running_loop()
    previous={}
    for sig in (signal.SIGTERM,signal.SIGINT):
        previous[sig]=signal.getsignal(sig)
        signal.signal(sig,lambda *_:loop.call_soon_threadsafe(stopped.set))
    waiter=None
    ready=Path(os.environ.get("INVSTBOT_CONTROL_READY_FILE") or Path(__file__).resolve().parents[1]/".control-ready.json")
    try:
        async with app.router.lifespan_context(app):
            ready.parent.mkdir(parents=True,exist_ok=True)
            fd,name=tempfile.mkstemp(prefix=".control-ready-",dir=ready.parent)
            with os.fdopen(fd,"w") as stream:
                json.dump({"pid":os.getpid(),"role":"control","ready":True},stream)
            os.replace(name,ready)
            waiter=asyncio.create_task(stopped.wait())
            guard=app.state.control_guard_task
            critical={guard,*app.state.control_tasks}
            done,_=await asyncio.wait({waiter,*critical},return_when=asyncio.FIRST_COMPLETED)
            if waiter not in done:
                for task in done: await task
                raise RuntimeError("A required Control component exited")
    finally:
        if waiter:
            waiter.cancel(); await asyncio.gather(waiter,return_exceptions=True)
        for sig,handler in previous.items(): signal.signal(sig,handler)
        try:
            if json.loads(ready.read_text())["pid"]==os.getpid(): ready.unlink()
        except (OSError,ValueError,KeyError): pass


def main():
    asyncio.run(serve())


if __name__=="__main__": main()
