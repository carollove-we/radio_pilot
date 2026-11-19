import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timezone


class Events:
    def __init__(self):
        self.listeners = defaultdict(set)
        self.loop = None
        self.designs = defaultdict(set)

    def link_design(self, conversation_id, design_id):
        self.designs[conversation_id].add(design_id)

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
        for queue in tuple(self.listeners[task_id]):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(event)
        for design_id in tuple(self.designs[task_id]):
            if kind in {"agent_message", "agent_progress"}:
                self.publish(design_id, kind, **data)
            else:
                self.publish(design_id, "design_activity", source_type=kind)

    @asynccontextmanager
    async def subscribe(self, task_id):
        queue = asyncio.Queue(maxsize=128)
        self.listeners[task_id].add(queue)
        try:
            yield queue
        finally:
            self.listeners[task_id].discard(queue)
