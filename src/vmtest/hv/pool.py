"""Schedule isolated native cases while pytest owns collection and reporting."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from queue import Queue


@contextmanager
def parallel_cases(jobs, limit, start, run, on_failure=None):
    count = min(limit, len(jobs))
    available = Queue()

    def execute(job):
        vm = available.get()
        try:
            return run(vm, job)
        finally:
            available.put(vm)

    with ExitStack() as guests, ThreadPoolExecutor(max_workers=count) as workers:
        # Each launch owns its cleanup, including partial pool startup failures.
        boots = [workers.submit(guests.enter_context(ExitStack()).enter_context, start(i+1))
                 for i in range(count)]
        for index, boot in enumerate(boots, 1):
            try:
                available.put(boot.result())
            except (TimeoutError, EOFError) as exc:
                if on_failure:
                    on_failure(index, exc)
                if available.empty() and index == count:
                    raise
        tasks = {job: workers.submit(execute, job) for job in jobs}
        try:
            yield tasks
        finally:
            for task in tasks.values():
                task.cancel()
