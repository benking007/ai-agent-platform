"""Operator CLI: validate, initialize/synchronize, run, export and inspect jobs."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import tempfile
import json
from pathlib import Path
import signal
import time

from .controller import Controller, read_manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validate", "sync", "once", "run", "status"))
    parser.add_argument("--manifest", type=Path, action="append", required=True)
    parser.add_argument("--root", action="append", required=True, help="service=/absolute/service/root")
    parser.add_argument("--database", type=Path, default=Path("data/collection.sqlite3"))
    parser.add_argument("--snapshot", type=Path, default=Path("data/collection-status.json"))
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    jobs = [job for filename in args.manifest for job in read_manifest(filename)]
    if len({job["id"] for job in jobs}) != len(jobs):
        parser.error("job identities must be globally unique")
    roots = {}
    for item in args.root:
        name, separator, path = item.partition("=")
        if not separator or not Path(path).is_absolute() or not Path(path).is_dir():
            parser.error("each root must be service=/existing/absolute/root")
        roots[name] = Path(path)
    if args.action == "validate":
        with tempfile.TemporaryDirectory(prefix='financial-manifest-validation-') as temporary:
            Controller(Path(temporary) / 'validation.db', jobs, roots, workers=args.workers)
        print(json.dumps({"valid": True, "jobs": len(jobs), "products": len({n for j in jobs for n in j["products"]})}))
        return
    controller = Controller(args.database, jobs, roots, workers=args.workers)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: controller.stopped.set())
    if args.action == "status":
        print(json.dumps(controller.snapshot(), ensure_ascii=False))
        return
    def sync_one(job):
        try:
            controller.sync(job)
        except Exception as exc:
            # Do not emit provider messages, arguments or raw credentials.
            print(json.dumps({'job': job['id'], 'sync': 'failed', 'reason': type(exc).__name__}), flush=True)
    if args.action != 'run':
        for job in jobs:
            sync_one(job)
        if args.action != 'sync':
            controller.tick()
        controller.export(args.snapshot)
        controller.prune()
        return
    # Discovery, work execution and heartbeat must not block each other. A slow
    # 60-second universe request cannot suspend exports or unrelated ready work.
    sync_due = {job['id']: 0.0 for job in jobs}
    sync_future, work = None, {}
    reserved = 1 if args.workers > 1 and any(controller.realtime(job) for job in jobs) else 0
    exported = pruned = 0.0
    with ThreadPoolExecutor(max_workers=1) as discovery, ThreadPoolExecutor(max_workers=args.workers) as workers:
        while not controller.stopped.is_set():
            now = time.monotonic()
            if sync_future is None or sync_future.done():
                due = min(jobs, key=lambda job: sync_due[job['id']]) if jobs else None
                if due and sync_due[due['id']] <= now:
                    sync_due[due['id']] = now + 300
                    sync_future = discovery.submit(sync_one, due)
            for future in list(work):
                if future.done():
                    future.result()
                    del work[future]
            while len(work) < args.workers:
                regular = sum(not controller.realtime(controller.jobs[item['job']]) for item in work.values())
                lane = 'realtime' if regular >= args.workers - reserved else None
                item = controller.claim(lane=lane)
                if item is None:
                    break
                work[workers.submit(controller.execute, item)] = item
            if now - exported >= 1:
                controller.export(args.snapshot)
                exported = now
            if now - pruned >= 3600:
                controller.prune()
                pruned = now
            controller.stopped.wait(.1)
        # SIGTERM is already propagated to subprocess groups through stopped.
        for future in work:
            future.result()
        controller.export(args.snapshot)


if __name__ == "__main__":
    main()
