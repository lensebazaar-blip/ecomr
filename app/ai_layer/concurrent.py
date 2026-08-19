import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")


class ChatCoordinator:
    """Lets shoppers keep browsing while multiple chats generate replies concurrently."""

    def __init__(self, max_inflight: int = 8) -> None:
        self._sem = asyncio.Semaphore(max_inflight)
        self._locks: dict[int, asyncio.Lock] = {}

    def lock_for(self, conversation_id: int) -> asyncio.Lock:
        lock = self._locks.get(conversation_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[conversation_id] = lock
        return lock

    async def run(self, conversation_id: int, work: Callable[[], Awaitable[T]]) -> T:
        async with self._sem:
            async with self.lock_for(conversation_id):
                return await work()
