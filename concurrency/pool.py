"""
Process pool for concurrent audio conversion.

Architecture
------------
- Job queue:    bounded mp.Queue, filled by a feeder thread as workers drain it.
- Result queue: mp.Queue written by workers; dispatcher thread reads it.
- Cancel event: mp.Event shared across all worker processes.
- Feeder:       daemon thread that trickles jobs in and accounts for any the
                run never reaches.
- Dispatcher:   daemon thread in the main process that drains the result queue
                and calls GUI callbacks via a thread-safe message queue.

Why the queue is bounded
------------------------
mp.Queue.put() does not write to the pipe — it buffers, and a background feeder
thread drains that buffer into the pipe. Loading a whole 1000-job queue up front
overruns the OS pipe buffer, that thread blocks mid-write, and if anything stops
consumption early (Cancel, a worker exiting, quitting mid-run) it stays blocked
forever. Python then hangs at interpreter shutdown joining it, and the app has to
be force-killed. A bounded queue plus cancel_join_thread() removes both halves of
that failure.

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
from audiomorph.engine.convert import ConversionJob, run_conversion, reserve_dest
from audiomorph.engine.verify import verify_bit_perfect
from audiomorph.engine.metadata import strip_replaygain, MUTAGEN_AVAILABLE
from audiomorph.engine.artwork import (
    find_sidecar_art, resolve_art, embed_picture, copy_art_to_folder,
)
from audiomorph.engine.formats import FORMATS


# How long to wait for workers to flush and exit before terminating them.
_SHUTDOWN_GRACE_S = 15.0

# If no worker says anything for this long while jobs are still outstanding,
# the pool is broken — typically a worker killed while holding the job
# queue's internal lock, which leaves every other worker blocked in get()
# forever. They stay *alive*, so 'all workers dead' never fires either.
_STALL_TIMEOUT_S = 600.0


# ── Status / message types ────────────────────────────────────────────────────

class JobStatus(Enum):
    PENDING    = auto()
    CONVERTING = auto()
    VERIFYING  = auto()
    SUCCESS    = auto()
    FAILED     = auto()
    CANCELLED  = auto()
    SKIPPED    = auto()


_TERMINAL = (JobStatus.SUCCESS, JobStatus.FAILED, JobStatus.CANCELLED)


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

    Every job taken from the queue leaves with exactly one terminal status,
    whatever goes wrong — the dispatcher counts on that to know when the run
    is finished.
    """
    while True:
        # Blocking get with a short timeout so we can check cancel_event.
        try:
            item = job_q.get(timeout=1.0)
        except queue.Empty:
            if cancel_event.is_set():
                break
            continue
        except (EOFError, OSError):
            break            # queue closed under us — nothing more to do

        if item is None:     # sentinel — this worker's signal to exit
            break

        job: ConversionJob
        job_id: int
        job, job_id = item

        # Cancelled between jobs: hand the status back rather than starting an
        # FFmpeg process that would only be torn down again.
        if cancel_event.is_set():
            result_q.put(ResultMsg(JobResult(job_id=job_id, status=JobStatus.CANCELLED)))
            break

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

        if job.probe.audio_stream_count > 1:
            _log(
                f"{job.source_path.name}: {job.probe.audio_stream_count} audio "
                f"streams, converting #{job.probe.audio_index + 1}"
            )

        # Cover art: one directory scan per folder, cached across jobs.
        art_mode = FORMATS[job.dest_format_key].cover_art
        cover: Optional[Path] = None
        if job.embed_cover_art:
            cover = find_sidecar_art(job.source_path.parent)

        # Claim the output path once, atomically, and use that one value for
        # the command, the log, verification and cleanup.
        dest: Optional[Path] = None
        try:
            dest = reserve_dest(job)
            dest = run_conversion(
                job,
                progress_cb=_progress,
                log_cb=_log,
                cancel_flag=cancel_event,
                cover=cover,
                dest=dest,
            )
        except BaseException as exc:          # noqa: BLE001 — a worker must never
            err = str(exc) or exc.__class__.__name__   # die owing a status
            status = JobStatus.CANCELLED if "Cancelled" in err else JobStatus.FAILED
            if dest is not None:
                try:
                    dest.unlink()
                except OSError:
                    pass
            result_q.put(ResultMsg(JobResult(
                job_id=job_id,
                status=status,
                error=err,
                elapsed_s=time.monotonic() - t0,
            )))
            if cancel_event.is_set() or isinstance(exc, (KeyboardInterrupt, SystemExit)):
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

        # ── Cover art ──
        # FFmpeg-muxed formats were handled during conversion. OGG and Opus
        # need a post-step. Anything that cannot carry a picture at all gets
        # the image dropped next to the output instead of losing it.
        if job.embed_cover_art and dest:
            embedded = False
            if art_mode == "mutagen":
                try:
                    art = resolve_art(job.source_path, cover)
                    if art and embed_picture(dest, art[0], art[1]):
                        _log(f"Embedded cover art ({len(art[0]) // 1024} KB)")
                        embedded = True
                except RuntimeError as exc:
                    _log(f"Cover art warning: {exc}")

            if art_mode == "" or (art_mode == "mutagen" and not embedded):
                copied = copy_art_to_folder(dest.parent, job.source_path, cover)
                if copied is not None:
                    _log(f"Cover art copied to output folder: {copied.name}")

        # ── Bit-perfect verification ──
        bit_perfect: Optional[bool] = None
        bp_msg = ""
        if job.verify_bit_perfect and dest and not cancel_event.is_set():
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

        # Honour a cancel that arrived while this job was running.
        if cancel_event.is_set():
            break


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

        # Bounded: keeps a few jobs in flight per worker without ever
        # overrunning the pipe buffer. See the module docstring.
        self._job_q: multiprocessing.Queue = multiprocessing.Queue(
            maxsize=self.max_workers * 4
        )
        # Undelivered jobs are worthless at shutdown — never block exit on them.
        self._job_q.cancel_join_thread()

        self._result_q: multiprocessing.Queue = multiprocessing.Queue()
        self._cancel_event: multiprocessing.Event = multiprocessing.Event()

        self._workers: list[multiprocessing.Process] = []
        self._feeder: Optional[threading.Thread] = None
        self._dispatcher: Optional[threading.Thread] = None

        self._total = 0
        self._succeeded = 0
        self._failed = 0
        self._cancelled = 0
        self._t0 = 0.0

    # ── Public interface ──────────────────────────────────────────────────────

    def submit_and_start(self, jobs: list[tuple[ConversionJob, int]]) -> None:
        """
        Start workers and begin feeding *jobs* to them.
        Each item is (ConversionJob, job_id).
        """
        if not jobs:
            return

        self._cancel_event.clear()
        self._total = len(jobs)
        self._succeeded = self._failed = self._cancelled = 0
        self._t0 = time.monotonic()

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
        for w in self._workers:
            w.start()

        # Workers are running before the queue is fed, so the feeder never has
        # to buffer more than the queue bound.
        self._feeder = threading.Thread(
            target=self._feed_loop,
            args=(list(jobs),),
            daemon=True,
            name="audiomorph-feeder",
        )
        self._feeder.start()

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

    # ── Feeder ────────────────────────────────────────────────────────────────

    def _feed_loop(self, jobs: list[tuple[ConversionJob, int]]) -> None:
        """Trickle jobs into the bounded queue, then post one sentinel per worker."""
        fed = 0
        for item in jobs:
            if self._cancel_event.is_set():
                break
            while not self._cancel_event.is_set():
                try:
                    self._job_q.put(item, timeout=0.2)
                    fed += 1
                    break
                except queue.Full:
                    continue
                except (ValueError, OSError):
                    return     # queue closed — dispatcher accounts for the rest

        # Jobs the run never reached still owe the UI a terminal status,
        # otherwise the queue bar stops short of 100% forever.
        for _job, job_id in jobs[fed:]:
            self._result_q.put(ResultMsg(JobResult(
                job_id=job_id, status=JobStatus.CANCELLED,
            )))

        for _ in self._workers:
            try:
                self._job_q.put(None, timeout=1.0)
            except (queue.Full, ValueError, OSError):
                break

    # ── Dispatcher ────────────────────────────────────────────────────────────

    def _route(self, msg) -> int:
        """Forward one message to the GUI. Returns 1 if it completed a job."""
        if isinstance(msg, ProgressMsg):
            self._on_progress(msg)
            return 0

        if isinstance(msg, LogMsg):
            self._on_log(msg.text)
            return 0

        if isinstance(msg, ResultMsg):
            r = msg.result
            terminal = r.status in _TERMINAL
            if terminal:
                if r.status == JobStatus.SUCCESS:
                    self._succeeded += 1
                elif r.status == JobStatus.CANCELLED:
                    self._cancelled += 1
                else:
                    self._failed += 1
            # Always forward so the GUI can update the status column.
            self._on_result(r)
            return 1 if terminal else 0

        return 0

    def _dispatch_loop(self) -> None:
        completed = 0
        last_msg = time.monotonic()
        while completed < self._total:
            try:
                msg = self._result_q.get(timeout=0.2)
            except queue.Empty:
                # Nothing in flight, and nothing left that could produce more.
                feeding = self._feeder is not None and self._feeder.is_alive()
                if not feeding and all(not w.is_alive() for w in self._workers):
                    break
                if time.monotonic() - last_msg > _STALL_TIMEOUT_S:
                    self._on_log(
                        f"No worker activity for {_STALL_TIMEOUT_S / 60:.0f} minutes — "
                        f"the pool looks wedged. Stopping and marking the rest failed."
                    )
                    self._cancel_event.set()
                    break
                continue
            last_msg = time.monotonic()
            completed += self._route(msg)

        completed += self._shutdown_workers()
        completed += self._flush_orphans()
        completed += self._fail_unaccounted(completed)

        elapsed = time.monotonic() - self._t0
        self._on_done(QueueDoneMsg(
            total=self._total,
            succeeded=self._succeeded,
            failed=self._failed,
            cancelled=self._cancelled,
            elapsed_s=elapsed,
        ))

    def _fail_unaccounted(self, completed: int) -> int:
        """
        Last resort: report any job that never produced a status.

        Only reachable if the pool broke — but leaving rows Pending forever
        with the Convert button disabled is the worst possible outcome.
        """
        missing = self._total - completed
        if missing <= 0:
            return 0
        self._failed += missing
        self._on_log(f"{missing} job(s) ended without reporting — marked failed.")
        return missing

    def _shutdown_workers(self) -> int:
        """
        Wait for workers to exit, still draining the result queue.

        A worker holding buffered messages cannot exit while nobody reads them,
        so joining without draining burns the full timeout on every worker —
        up to ~100 s of dead UI at the end of a large run.
        """
        completed = 0
        deadline = time.monotonic() + _SHUTDOWN_GRACE_S
        while time.monotonic() < deadline and any(w.is_alive() for w in self._workers):
            try:
                completed += self._route(self._result_q.get(timeout=0.1))
            except queue.Empty:
                continue

        for w in self._workers:
            if w.is_alive():
                w.terminate()
            w.join(timeout=2)

        # Whatever the workers managed to write before exiting.
        while True:
            try:
                completed += self._route(self._result_q.get_nowait())
            except queue.Empty:
                break
        return completed

    def _flush_orphans(self) -> int:
        """
        Report anything still sitting in the job queue as cancelled.

        A cancelled run leaves whatever the feeder had already handed over but
        no worker consumed; without this those rows stay "Pending" forever.
        """
        completed = 0
        while True:
            try:
                item = self._job_q.get_nowait()
            except (queue.Empty, ValueError, OSError):
                break
            if item is None:
                continue
            _job, job_id = item
            completed += self._route(ResultMsg(JobResult(
                job_id=job_id, status=JobStatus.CANCELLED,
            )))
        return completed
