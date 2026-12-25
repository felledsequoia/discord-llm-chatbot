"""The shared cache: one computation for everyone who asks at the same time, and no error is ever kept."""

import asyncio

import pytest

from bot.single_flight_cache import SingleFlightCache


class Work:
    """Counts how often it runs. Each run waits for ``go``, then answers or raises."""

    def __init__(self, error: Exception | None = None) -> None:
        self.runs = 0
        self.go = asyncio.Event()
        self.error = error

    async def __call__(self) -> str:
        self.runs += 1
        run = self.runs
        await self.go.wait()
        if self.error:
            raise self.error
        return f"answer {run}"


async def test_callers_at_the_same_time_share_one_computation() -> None:
    cache, work = SingleFlightCache(ttl_s=60), Work()
    callers = [asyncio.create_task(cache.get_or_compute("k", work)) for _ in range(3)]
    await asyncio.sleep(0)
    work.go.set()
    assert await asyncio.gather(*callers) == [("answer 1", False), ("answer 1", True), ("answer 1", True)]
    assert await cache.get_or_compute("k", work) == ("answer 1", True)
    assert work.runs == 1


async def test_a_caller_who_gives_up_does_not_stop_the_others() -> None:
    cache, work = SingleFlightCache(ttl_s=60), Work()
    first, second = (asyncio.create_task(cache.get_or_compute("k", work)) for _ in range(2))
    await asyncio.sleep(0)
    first.cancel()
    work.go.set()
    assert await second == ("answer 1", True)
    assert work.runs == 1


async def test_an_error_reaches_everyone_and_the_next_caller_tries_again() -> None:
    cache, broken = SingleFlightCache(ttl_s=60), Work(error=RuntimeError("model down"))
    callers = [asyncio.create_task(cache.get_or_compute("k", broken)) for _ in range(2)]
    broken.go.set()
    results = await asyncio.gather(*callers, return_exceptions=True)
    assert [str(result) for result in results] == ["model down", "model down"]
    working = Work()
    working.go.set()
    assert await cache.get_or_compute("k", working) == ("answer 1", False)


@pytest.mark.parametrize(("ttl_s", "runs"), [(60, 1), (0, 2)])
async def test_an_answer_is_kept_until_its_time_is_up(ttl_s: float, runs: int) -> None:
    cache, work = SingleFlightCache(ttl_s=ttl_s), Work()
    work.go.set()
    for _ in range(2):
        await cache.get_or_compute("k", work)
    assert work.runs == runs


async def test_a_full_cache_forgets_what_was_not_used_for_longest() -> None:
    cache, work = SingleFlightCache(ttl_s=60, max_entries=2), Work()
    work.go.set()
    for key in ("a", "b", "a", "c"):
        await cache.get_or_compute(key, work)
    kept = {key: (await cache.get_or_compute(key, work))[1] for key in ("a", "c", "b")}
    assert kept == {"a": True, "c": True, "b": False}
