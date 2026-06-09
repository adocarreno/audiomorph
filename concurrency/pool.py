"""
Process pool for concurrent audio conversion.

Architecture
------------
- Job queue:   mp.Queue filled by the main process; workers read from it.
- Result queue: mp.Queue written by workers; dispatcher thread reads it.
- Cancel event: mp.Event shared across all worker processes.
- Dispatcher:   daemon thread in the main process that drains the result queue
                and calls GUI callbacks via thread-safe message queue.

Worker processes import only engine modules (no GUI), so spawn-mode pickling
works correctly on macOS and Windows.
"""
from __future__ import annotations

import multiprocessing
import queue
import threading
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import Callable, Optional

# Imported inside the worker to avoid pickling issues with some platforms.
# (All imports here run in the main process.)
from audiomorph.engine.convert import ConversionJob, run_conversion
from audiomorph.engine.verify import verify_bit_perfect
from audiomorph.engine.metadata import strip_replaygain, MUTAGEN_AVAILABLE


# ── Status / message types ────────────────────────────────────────────────────

class JobStatus(Enum):
    PENDING    = auto()
    CONVERTING = auto()
    VERIFYING  = auto()
    SUCCESS    = auto()
    FAILED     = auto()
    CANCELLED  = auto()
    SKIPPED    = auto()


@dataclass
class JobResult:
    job_id: int
    status: JobStatus
    dest_path: Optional[Path] = None
    error: str = ""
    bit_perfect: Optional[bool] = None
    bit_perfect_msg: str = ""
    stripped_tags: list[str] = field(default_factory=list)
    elapsed_s: float = 0.0


@dataclass
class ProgressMsg:
    job_id: int
    percent: float
    out_time_ms: int = 0
    speed: str = ""


@dataclass
class LogMsg:
    text: str


@dataclass
class ResultMsg:
    result: JobResult


@dataclass
class QueueDoneMsg:
    total: int
    succeeded: int
    failed: int
    cancelled: int
    elapsed_s: float


# ── Worker (module-level so it is picklable under "spawn") ────────────────────

def _worker_process(
    job_q: multiprocessing.Queue,
    result_q: multiprocessing.Queue,
    cancel_event: multiprocessing.Event,
    worker_id: int,
) -> None:
    """
    Consume (job, job_id) tuples from *job_q* until a sentinel (None) is
    received or *cancel_event* is set.  Results go to *result_q*.
    """
    while True:
        # Blocking get with a short timeout so we can check cancel_event.
        try:
            item = job_q.get(timeout=1.0)
        except Exception:
            if cancel_event.is_set():
                break
            continue

        if item is None:   # sentinel — this worker's signal to exit
            break

        job: ConversionJob
        job_id: int
        job, job_id = item

        t0 = time.monotonic()

        def _log(text: str) -> None:
            result_q.put(LogMsg(f"[W{worker_id}] {text}"))

        def _progress(p) -> None:
            result_q.put(ProgressMsg(
                job_id=job_id,
                percent=p.percent,
                out_time_ms=p.out_time_ms,
                speed=p.speed,
            ))

        # Signal UI: job is starting.
        result_q.put(ResultMsg(JobResult(job_id=job_id, status=JobStatus.CONVERTING)))

        dest: Optional[Path] = None
        try:
            dest = run_conversion(
                job,
                progress_cb=_progress,
                log_cb=_log,
                cancel_flag=cancel_event,
            )
        except RuntimeError as exc:
            err = str(exc)
            status = JobStatus.CANCELLED if "Cancelled" in err else JobStatus.FAILED
            # Remove partial output.
            try:
                candidate = job.dest_path()
                if candidate.exists():
                    candidate.unlink()
            except OSError:
                pass
            result_q.put(ResultMsg(JobResult(
                job_id=job_id,
                status=status,
                error=err,
                elapsed_s=time.monotonic() - t0,
            )))
            if cancel_event.is_set():
                break
            continue

        # ── ReplayGain strip ──
        stripped: list[str] = []
        if MUTAGEN_AVAILABLE and dest:
            try:
                _, stripped = strip_replaygain(dest)
                if stripped:
                    _log(f"Stripped ReplayGain tags: {', '.join(stripped)}")
            except RuntimeError as exc:
                _log(f"ReplayGain strip warning: {exc}")

        # ── Bit-perfect verification ──
        bit_perfect: Optional[bool] = None
        bp_msg = ""
        if job.verify_bit_perfect and dest:
            result_q.put(ResultMsg(JobResult(job_id=job_id, status=JobStatus.VERIFYING)))
            _log("Running bit-perfect verification…")
            try:
                bit_perfect, bp_msg = verify_bit_perfect(job.source_path, dest)
                _log(f"Verification: {bp_msg}")
            except Exception as exc:
                bp_msg = f"Verification error: {exc}"
                bit_perfect = False

        result_q.put(ResultMsg(JobResult(
            job_id=job_id,
            status=JobStatus.SUCCESS,
            dest_path=dest,
            bit_perfect=bit_perfect,
            bit_perfect_msg=bp_msg,
            stripped_tags=stripped,
            elapsed_s=time.monotonic() - t0,
        )))


# ── Pool manager ──────────────────────────────────────────────────────────────

class ConversionPool:
    """
    Manages worker processes and routes messages back to the GUI.

    All *on_* callbacks are called from a background dispatcher thread.
    They must be thread-safe (the GUI bridges to the main thread via
    queue.SimpleQueue + tkinter.after()).
    """

    def __init__(
        self,
        max_workers: int,
        on_progress: Callable[[ProgressMsg], None],
        on_log: Callable[[str], None],
        on_result: Callable[[JobResult], None],
        on_done: Callable[[QueueDoneMsg], None],
    ) -> None:
        self.max_workers = max(1, max_workers)
        self._on_progress = on_progress
        self._on_log = on_log
        self._on_result = on_result
        self._on_done = on_done

        self._job_q: multiprocessing.Queue = multiprocessing.Queue()
        self._result_q: multiprocessing.Queue = multiprocessing.Queue()
        self._cancel_event: multiprocessing.Event = multiprocessing.Event()

        self._workers: list[multiprocessing.Process] = []
        self._dispatcher: Optional[threading.Thread] = None

        self._total = 0
        self._succeeded = 0
        self._failed = 0
        self._cancelled = 0
        self._t0 = 0.0

    # ── Public interface ──────────────────────────────────────────────────────

    def submit_and_start(self, jobs: list[tuple[ConversionJob, int]]) -> None:
        """
        Load *jobs* into the queue and start worker processes.
        Each item is (ConversionJob, job_id).
        """
        if not jobs:
            return

        self._cancel_event.clear()
        self._total = len(jobs)
        self._succeeded = self._failed = self._cancelled = 0
        self._t0 = time.monotonic()

        for item in jobs:
            self._job_q.put(item)

        n_workers = min(self.max_workers, len(jobs))

        self._workers = [
            multiprocessing.Process(
                target=_worker_process,
                args=(self._job_q, self._result_q, self._cancel_event, i),
                daemon=True,
                name=f"audiomorph-worker-{i}",
            )
            for i in range(n_workers)
        ]

        # Send one sentinel per worker so each knows when the queue is drained.
        for _ in self._workers:
            self._job_q.put(None)

        for w in self._workers:
            w.start()

        self._dispatcher = threading.Thread(
            target=self._dispatch_loop,
            daemon=True,
            name="audiomorph-dispatcher",
        )
        self._dispatcher.start()

    def cancel(self) -> None:
        """Signal all workers to stop after the current file."""
        self._cancel_event.set()

    def is_running(self) -> bool:
        return self._dispatcher is not None and self._dispatcher.is_alive()

    # ── Dispatcher ────────────────────────────────────────────────────────────

    def _dispatch_loop(self) -> None:
        completed = 0
        while True:
            try:
                msg = self._result_q.get(timeout=0.2)
            except queue.Empty:
                # Check whether all workers have exited.
                if all(not w.is_alive() for w in self._workers):
                    break
                continue

            if isinstance(msg, ProgressMsg):
                self._on_progress(msg)

            elif isinstance(msg, LogMsg):
                self._on_log(msg.text)

            elif isinstance(msg, ResultMsg):
                r = msg.result
                # Only terminal statuses count as "completed".
                if r.status in (
                    JobStatus.SUCCESS,
                    JobStatus.FAILED,
                    JobStatus.CANCELLED,
                ):
                    completed += 1
                    if r.status == JobStatus.SUCCESS:
                        self._succeeded += 1
                    elif r.status == JobStatus.CANCELLED:
                        self._cancelled += 1
                    else:
                        self._failed += 1
                # Always forward so the GUI can update the status column.
                self._on_result(r)

                if completed >= self._total:
                    break

        # Drain any remaining workers.
        for w in self._workers:
            w.join(timeout=10)
            if w.is_alive():
                w.terminate()
                w.join(timeout=3)

        elapsed = time.monotonic() - self._t0
        self._on_done(QueueDoneMsg(
            total=self._total,
            succeeded=self._succeeded,
            failed=self._failed,
            cancelled=self._cancelled,
            elapsed_s=elapsed,
        ))
