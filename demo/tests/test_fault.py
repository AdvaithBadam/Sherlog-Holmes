import asyncio

import pytest

from services.order_service import FaultController


def test_partial_injection_rolls_back_and_can_retry():
    class Pool:
        def __init__(self):
            self.available = asyncio.Queue()
            self.available.put_nowait("first")

        def get_max_size(self):
            return 2

        async def acquire(self, timeout):
            return await asyncio.wait_for(self.available.get(), timeout)

        async def release(self, connection, timeout):
            self.available.put_nowait(connection)

    async def exercise():
        pool = Pool()
        controller = FaultController(pool, 0.05)
        with pytest.raises(TimeoutError):
            await controller.inject()
        assert pool.available.qsize() == 1
        assert not controller.status()["active"]
        pool.available.put_nowait("second")
        results = await asyncio.gather(controller.inject(), controller.inject())
        assert all(result == {"active": True, "held_connections": 2} for result in results)
        await asyncio.gather(controller.reset(), controller.reset())
        assert pool.available.qsize() == 2

    asyncio.run(exercise())
