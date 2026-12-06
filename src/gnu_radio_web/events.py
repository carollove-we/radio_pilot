import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timezone


class Events:
    def __init__(self):
        self.listeners = defaultdict(set)
        self.loop = None
        self.aliases = {}

    def link_design(self, conversation_id, design_id):
        previous = self.aliases.get(conversation_id)
        if previous and previous != design_id:
            self.aliases.pop(previous, None)
        self.aliases[conversation_id] = design_id
        self.aliases[design_id] = conversation_id

    def publish(self, task_id, kind, **data):
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if self.loop is not None and current is not self.loop:
            self.loop.call_soon_threadsafe(lambda: self.publish(task_id, kind, **data))
            return
        event = {
            "type": kind,
            "task_id": task_id,
            "time": datetime.now(timezone.utc).isoformat(),
            **data,
        }
        peer = self.aliases.get(task_id)
        for identity in (task_id, peer) if peer else (task_id,):
            for queue in tuple(self.listeners[identity]):
                if queue.full():
                    queue.get_nowait()
                queue.put_nowait({**event, "task_id": identity})

    @asynccontextmanager
    async def subscribe(self, task_id):
        queue = asyncio.Queue(maxsize=128)
        self.listeners[task_id].add(queue)
        try:
            yield queue
        finally:
            self.listeners[task_id].discard(queue)
