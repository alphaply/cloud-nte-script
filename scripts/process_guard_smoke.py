"""Crash a disposable worker and verify its real Chrome descendants are reclaimed."""

import asyncio
import multiprocessing as mp
import os
import tempfile
import time
from pathlib import Path

import psutil

from cloud_nte.core.config import Settings
from cloud_nte.core.process_guard import ProcessGuard, isolated_worker
from cloud_nte.runtime.browser import BrowserSession


def browser_worker(profile, ready):
    async def run():
        async with BrowserSession(Settings().chrome_path, Path(profile)) as browser:
            await browser.page.goto("data:text/html,<h1>Disposable worker</h1>")
            children = [(p.pid, p.create_time()) for p in psutil.Process().children(recursive=True)]
            ready.send(children)
            await asyncio.sleep(120)

    asyncio.run(run())


def main():
    context = mp.get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    gate = context.Event()
    with tempfile.TemporaryDirectory(prefix="cloud-nte-guard-") as directory:
        worker = context.Process(
            target=isolated_worker, args=(browser_worker, os.getpid(), gate, directory, writer)
        )
        worker.start()
        guard = ProcessGuard(worker.pid)
        gate.set()
        children = []
        try:
            assert reader.poll(45), "Browser did not start"
            children = reader.recv()
            assert children
            worker.kill()
            worker.join(5)
            guard.close()
            deadline = time.monotonic() + 10
            remaining = []
            while time.monotonic() < deadline:
                remaining = []
                for pid, created in children:
                    try:
                        process = psutil.Process(pid)
                        if (
                            process.create_time() == created
                            and process.status() != psutil.STATUS_ZOMBIE
                        ):
                            remaining.append(pid)
                    except psutil.NoSuchProcess:
                        pass
                if not remaining:
                    break
                time.sleep(0.2)
            assert not remaining, f"Orphaned test browser processes: {remaining}"
            print(f"Abrupt worker crash reclaimed all {len(children)} Chrome/driver descendants")
        finally:
            guard.close()
            if worker.is_alive():
                worker.kill()
                worker.join(5)
            for pid, created in children:
                try:
                    process = psutil.Process(pid)
                    if process.create_time() == created:
                        process.kill()
                except psutil.NoSuchProcess:
                    pass
            reader.close()
            writer.close()


if __name__ == "__main__":
    main()
