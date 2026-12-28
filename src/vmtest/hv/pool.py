"""Schedule isolated native cases while pytest owns collection and reporting."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager
from queue import Queue


@contextmanager
def parallel_cases(jobs, limit, start, run, on_failure=None, stop=None):
    count = min(limit, len(jobs))
    available = Queue()

    def execute(job):
        vm = available.get()
        try:
            return run(vm, job)
        finally:
            available.put(vm)

    def boot(index, stack):
        try:
            available.put(stack.enter_context(start(index)))
        except (TimeoutError, EOFError) as exc:
            if stop is None or not stop.is_set():
                if on_failure:
                    on_failure(index, exc)
            return exc

    with ExitStack() as guests, ThreadPoolExecutor(max_workers=count) as launches, \
            ThreadPoolExecutor(max_workers=count) as workers:
        boots = [launches.submit(boot, i + 1, guests.enter_context(ExitStack())) for i in range(count)]
        tasks = {}
        try:
            # Begin dispatch with the first ready guest. Late guests join the same queue.
            for future in as_completed(boots):
                failure = future.result()
                if failure is None:
                    break
            else:
                raise failure
            tasks = {job: workers.submit(execute, job) for job in jobs}
            yield tasks
        finally:
            if stop is not None:
                stop.set()
            for task in tasks.values():
                task.cancel()
        for future in boots:
            future.result()
