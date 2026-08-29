"""
Main application window.

Layout
------
  ┌──────────┬───────────────────────────────────────┐
  │ Controls │ Toolbar + QueueView                   │
  │  Panel   ├───────────────────────────────────────┤
  │          │ Output folder row + action buttons    │
  ├──────────┴───────────────────────────────────────┤
  │ ProgressPanel  (two bars + log)                  │
  └──────────────────────────────────────────────────┘

Threading model
---------------
The ConversionPool dispatcher thread puts messages onto self._msg_q
(a queue.SimpleQueue).  self._poll() is scheduled via after() every 50 ms
and drains the queue on the main thread, keeping tkinter happy.
"""
from __future__ import annotations

import os
import queue as _queue
import threading
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from pathlib import Path
from tkinter import filedialog
from typing import Optional

import customtkinter as ctk

from audiomorph.concurrency.pool import (
    ConversionPool, JobResult, JobStatus,
    ProgressMsg, QueueDoneMsg,
)
from audiomorph.engine.convert import ConversionJob
from audiomorph.engine.ffprobe import validate_one
from audiomorph.engine.formats import DEST_FORMATS, FORMATS

from . import settings
from .controls import ControlsPanel
from .dialogs import PreflightDialog, SummaryDialog
from .progress_panel import ProgressPanel
from .queue_view import QueueView

# Probing is subprocess-bound, but each spawn holds the GIL briefly, and
# too many threads starve the Tk main loop — reintroducing the very freeze
# this is meant to remove. Measured on 1000 files:
#     2 threads  17.9 s total,   52 ms longest UI block
#     4 threads   8.9 s total,   70 ms
#     8 threads   7.8 s total, 2845 ms   <- window stops repainting
# 4 buys almost all the throughput and keeps the UI live. Scaled down on
# smaller machines; the ceiling is about GIL contention, not core count,
# so raising it on a bigger box would not help.
PROBE_WORKERS = max(2, min(4, os.cpu_count() or 4))


class MainWindow(ctk.CTk):
    def __init__(self, ffmpeg_ok: bool) -> None:
        super().__init__()
        self._ffmpeg_ok = ffmpeg_ok
        self.title("AudioMorph")
        self.geometry("1260x820")
        self.minsize(900, 600)

        self._msg_q: _queue.SimpleQueue = _queue.SimpleQueue()
        self._pool: Optional[ConversionPool] = None
        self._running = False
        self._total_jobs = 0
        self._done_jobs = 0
        self._bp_results: list[tuple[str, bool, str]] = []
        self._rejected: list = []          # ValidationResults excluded at add time
        self._scanning = False
        self._scan_pending: list = []      # probed results awaiting a batch insert
        self._scan_root: Optional[Path] = None   # folder root for this scan
        self._progress_latest: dict[int, ProgressMsg] = {}
        self._active_jobs: dict[int, int] = {}   # job_id → display slot
        self._free_slots: list[int] = []
        self._scan_seen = 0
        self._scan_total = 0

        self._build_layout()
        self._restore_window_settings()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(50, self._poll)

    # ── Persistence ───────────────────────────────────────────────────────────

    def _restore_window_settings(self) -> None:
        outdir = settings.load().get("output_dir")
        if outdir:
            self._outdir_var.set(outdir)

    def _on_close(self) -> None:
        data = self._controls.snapshot()
        data["output_dir"] = self._outdir_var.get().strip()
        settings.save(data)
        if self._pool is not None and self._running:
            self._pool.cancel()
        self.destroy()

    # ── Layout ────────────────────────────────────────────────────────────────

    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # Left: controls
        self._controls = ControlsPanel(self, on_change=self._on_controls_change, width=260)
        self._controls.grid(row=0, column=0, sticky="nsew", padx=(8, 4), pady=8)

        # Right: toolbar + queue + bottom bar
        right = ctk.CTkFrame(self)
        right.grid(row=0, column=1, sticky="nsew", padx=(4, 8), pady=8)
        right.grid_rowconfigure(1, weight=1)
        right.grid_columnconfigure(0, weight=1)

        self._build_toolbar(right)

        self._queue_view = QueueView(right)
        self._queue_view.grid(row=1, column=0, sticky="nsew", padx=4, pady=4)

        self._build_bottom_bar(right)

        # Bottom: progress panel
        self._progress = ProgressPanel(self)
        self._progress.grid(row=1, column=0, columnspan=2, sticky="ew", padx=8, pady=(0, 8))

    def _build_toolbar(self, parent) -> None:
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=4, pady=(4, 0))

        self._btn_add_files = ctk.CTkButton(
            bar, text="+ Add Files", width=100, command=self._add_files)
        self._btn_add_folder = ctk.CTkButton(
            bar, text="+ Add Folder", width=110, command=self._add_folder)
        self._btn_remove = ctk.CTkButton(
            bar, text="Remove Selected", width=130,
            fg_color=("gray70", "gray30"), command=self._remove_selected)
        self._btn_clear = ctk.CTkButton(
            bar, text="Clear All", width=90,
            fg_color=("gray70", "gray30"), command=self._clear_queue)
        for b in (self._btn_add_files, self._btn_add_folder,
                  self._btn_remove, self._btn_clear):
            b.pack(side="left", padx=4)

        # Fixed width and anchor: a label that resizes with its text
        # relayouts the entire window on every update.
        self._scan_lbl = ctk.CTkLabel(bar, text="", width=170, anchor="w",
                                      font=ctk.CTkFont(size=12))
        self._scan_lbl.pack(side="left", padx=10)

    def _build_bottom_bar(self, parent) -> None:
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.grid(row=2, column=0, sticky="ew", padx=4, pady=(0, 4))
        bar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(bar, text="Output Folder:").grid(row=0, column=0, padx=(4, 6))
        self._outdir_var = tk.StringVar(value=str(Path.home() / "AudioMorph_Output"))
        self._outdir_entry = ctk.CTkEntry(bar, textvariable=self._outdir_var)
        self._outdir_entry.grid(row=0, column=1, sticky="ew", padx=4)
        ctk.CTkButton(bar, text="Browse…", width=80, command=self._browse_outdir).grid(row=0, column=2, padx=4)

        self._convert_btn = ctk.CTkButton(
            bar, text="Convert", width=100,
            command=self._start_conversion,
            state="normal" if self._ffmpeg_ok else "disabled",
        )
        self._convert_btn.grid(row=0, column=3, padx=4)

        self._cancel_btn = ctk.CTkButton(
            bar, text="Cancel", width=90,
            fg_color=("gray70", "gray30"),
            command=self._cancel,
            state="disabled",
        )
        self._cancel_btn.grid(row=0, column=4, padx=4)

    # ── File management ───────────────────────────────────────────────────────

    def _add_files(self) -> None:
        if self._running or self._scanning:
            return
        paths = filedialog.askopenfilenames(
            title="Add audio files",
            filetypes=[
                ("Audio files", "*.wav *.flac *.ape *.aiff *.aif *.aifc *.m4a *.mp3 *.ogg *.opus"),
                ("All files", "*.*"),
            ],
        )
        if paths:
            self._enqueue_paths([Path(p) for p in paths])

    def _add_folder(self) -> None:
        if self._running or self._scanning:
            return
        folder = filedialog.askdirectory(title="Add folder")
        if not folder:
            return
        exts = {".wav", ".flac", ".ape", ".aiff", ".aif", ".aifc", ".m4a", ".mp3", ".ogg", ".opus"}
        paths = [p for p in Path(folder).rglob("*") if p.suffix.lower() in exts]
        if paths:
            self._enqueue_paths(paths, source_root=Path(folder))

    def _enqueue_paths(self, paths: list[Path],
                       source_root: Optional[Path] = None) -> None:
        """
        Probe *paths* off the main thread.

        ffprobe costs ~40 ms per file and this used to run in a plain loop on
        the Tk thread, so adding 1000 files froze the window for the best part
        of a minute. Probing is I/O-bound, so a thread pool is enough.
        """
        if self._scanning or self._running:
            return

        self._scanning = True
        self._scan_root = source_root
        self._set_toolbar_enabled(False)
        self._scan_seen = 0
        self._scan_total = len(paths)
        self._scan_lbl.configure(text=f"Scanning 0 / {len(paths)}…")
        self._progress.log(f"Scanning {len(paths)} file(s)…")

        def work() -> None:
            try:
                with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
                    for vr in pool.map(validate_one, paths):
                        self._msg_q.put(("probed", vr))
            finally:
                self._msg_q.put(("probe_done", len(paths)))

        threading.Thread(target=work, daemon=True,
                         name="audiomorph-probe").start()

    def _flush_scan_batch(self) -> None:
        """Insert probed rows in batches so the tree is touched once per tick."""
        if not self._scan_pending:
            return
        batch, self._scan_pending = self._scan_pending, []
        self._queue_view.add_files(batch, source_root=self._scan_root)

    def _set_toolbar_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for b in (self._btn_add_files, self._btn_add_folder,
                  self._btn_remove, self._btn_clear):
            b.configure(state=state)

    def _remove_selected(self) -> None:
        self._queue_view.remove_selected()
        self._update_sample_rate_hint()

    def _clear_queue(self) -> None:
        self._queue_view.clear()

    def _browse_outdir(self) -> None:
        folder = filedialog.askdirectory(title="Output folder")
        if folder:
            self._outdir_var.set(folder)

    # ── Conversion ────────────────────────────────────────────────────────────

    def _start_conversion(self) -> None:
        if self._running:
            return

        job_ids = self._queue_view.all_job_ids()
        if not job_ids:
            self._progress.log("Queue is empty — nothing to convert.")
            return

        import shutil as _shutil
        if not (_shutil.which("ffmpeg") and _shutil.which("ffprobe")):
            from .dialogs import FFmpegMissingDialog
            self._progress.log("FFmpeg is no longer on PATH — cannot start.")
            FFmpegMissingDialog(self)
            return

        outdir = Path(self._outdir_var.get().strip())
        if not outdir.exists():
            try:
                outdir.mkdir(parents=True)
            except OSError as exc:
                self._progress.log(f"Cannot create output folder: {exc}")
                return

        # Build validation list for pre-flight.
        from audiomorph.engine.ffprobe import ValidationResult, ProbeResult
        vr_valid: list[ValidationResult] = []
        vr_invalid: list[ValidationResult] = list(self._rejected)
        for jid in job_ids:
            path = self._queue_view.get_path(jid)
            probe = self._queue_view.get_probe(jid)
            if path and probe:
                vr_valid.append(ValidationResult(path=path, valid=True, probe=probe))

        dlg = PreflightDialog(self, valid=vr_valid, invalid=vr_invalid)
        if not dlg.accepted:
            return

        # Build ConversionJob list.
        fmt_key = self._controls.get_dest_format_key()
        bit_depth = self._controls.get_bit_depth()
        sample_rate = self._controls.get_sample_rate()
        compression = self._controls.get_compression_level()
        bitrate = self._controls.get_bitrate_kbps()
        quality = self._controls.get_quality()
        verify_bp = self._controls.get_verify_bit_perfect()
        embed_art = self._controls.get_embed_cover_art()
        keep_tree = self._controls.get_preserve_tree()
        n_workers = self._controls.get_workers()

        dest_spec = DEST_FORMATS[fmt_key]

        jobs: list[tuple[ConversionJob, int]] = []
        for jid in job_ids:
            path = self._queue_view.get_path(jid)
            probe = self._queue_view.get_probe(jid)
            if path is None or probe is None:
                continue

            # Bit-perfect only makes sense lossless→lossless with no resampling/depth change.
            src_spec = FORMATS.get(probe.format_key)
            can_bp = (
                verify_bp
                and src_spec is not None
                and src_spec.lossless
                and dest_spec.lossless
                and sample_rate == probe.sample_rate
                # A source whose depth ffprobe could not read is not
                # eligible: `bit_depth == (probe.bit_depth or bit_depth)`
                # was always true when probe.bit_depth was 0.
                and probe.bit_depth > 0
                and bit_depth == probe.bit_depth
            )

            job = ConversionJob(
                source_path=path,
                dest_dir=outdir,
                dest_format_key=fmt_key,
                probe=probe,
                bit_depth=bit_depth,
                sample_rate=sample_rate,
                compression_level=compression,
                bitrate_kbps=bitrate,
                quality=quality,
                verify_bit_perfect=can_bp,
                embed_cover_art=embed_art,
                source_root=(self._queue_view.get_root(jid)
                             if keep_tree else None),
            )
            jobs.append((job, jid))

        if not jobs:
            return

        # Reset UI state.
        self._running = True
        self._total_jobs = len(jobs)
        self._done_jobs = 0
        self._bp_results = []
        self._active_jobs.clear()
        self._free_slots.clear()
        self._progress.reset()
        self._progress.clear_log()
        self._progress.log(f"Starting {self._total_jobs} job(s) → {outdir}")
        self._convert_btn.configure(state="disabled")
        self._cancel_btn.configure(state="normal")
        # Editing the queue mid-run detaches results from their rows.
        self._set_toolbar_enabled(False)

        self._pool = ConversionPool(
            max_workers=n_workers,
            on_progress=lambda m: self._msg_q.put(("progress", m)),
            on_log=lambda t: self._msg_q.put(("log", t)),
            on_result=lambda r: self._msg_q.put(("result", r)),
            on_done=lambda d: self._msg_q.put(("done", d)),
        )
        self._pool.submit_and_start(jobs)

    def _cancel(self) -> None:
        if self._pool:
            self._pool.cancel()
            self._progress.log("Cancel requested — waiting for current files to stop…")
            self._cancel_btn.configure(state="disabled")

    # ── Message pump (runs on main thread via after()) ────────────────────────

    def _poll(self) -> None:
        for _ in range(200):   # drain up to 200 messages per tick
            try:
                kind, payload = self._msg_q.get_nowait()
            except _queue.Empty:
                break
            self._dispatch(kind, payload)
        if self._scanning:
            self._flush_scan_batch()
            self._scan_lbl.configure(
                text=f"Scanning {self._scan_seen} / {self._scan_total}…")
        if self._progress_latest:
            rows = {}
            for job_id, msg in self._progress_latest.items():
                slot = self._active_jobs.get(job_id)
                if slot is None:
                    continue
                path = self._queue_view.get_path(job_id)
                rows[slot] = (path.name if path else f"job {job_id}",
                              msg.percent, msg.speed)
            if rows:
                self._progress.set_worker_progress(rows)
            self._progress_latest.clear()
        self._progress.flush_log()
        self.after(50, self._poll)

    def _dispatch(self, kind: str, payload) -> None:
        if kind == "progress":
            # Only the newest sample per job can matter; collapse the rest.
            self._progress_latest[payload.job_id] = payload

        elif kind == "log":
            self._progress.log(payload)

        elif kind == "result":
            r: JobResult = payload
            if r.status == JobStatus.CONVERTING and r.job_id not in self._active_jobs:
                self._active_jobs[r.job_id] = (
                    self._free_slots.pop() if self._free_slots
                    else len(self._active_jobs)
                )
            if r.status in (JobStatus.SUCCESS, JobStatus.FAILED, JobStatus.CANCELLED):
                slot = self._active_jobs.pop(r.job_id, None)
                if slot is not None:
                    self._free_slots.append(slot)
                self._done_jobs += 1
                self._progress.set_queue_progress(self._done_jobs, self._total_jobs)
                if r.status == JobStatus.SUCCESS:
                    result_text = r.dest_path.name if r.dest_path else ""
                    if r.bit_perfect is not None:
                        result_text += "  [✓ bit-perfect]" if r.bit_perfect else "  [✗ mismatch]"
                        self._bp_results.append((
                            self._queue_view.get_path(r.job_id).name if self._queue_view.get_path(r.job_id) else "?",
                            r.bit_perfect,
                            r.bit_perfect_msg,
                        ))
                elif r.status == JobStatus.FAILED:
                    result_text = r.error[:80]
                else:
                    result_text = "Cancelled"
            else:
                result_text = ""

            self._queue_view.set_status(r.job_id, r.status, result_text)

        elif kind == "probed":
            vr = payload
            if vr.valid:
                self._scan_pending.append(vr)
            else:
                self._rejected.append(vr)
            self._scan_seen += 1

        elif kind == "probe_done":
            self._flush_scan_batch()
            self._scanning = False
            self._scan_seen = 0
            self._scan_lbl.configure(text="")
            self._set_toolbar_enabled(True)
            added = self._queue_view.count()
            if self._rejected:
                self._progress.log(
                    f"Excluded {len(self._rejected)} file(s) — see Pre-flight for the list."
                )
            self._progress.log(f"Queue now holds {added} file(s).")
            self._update_sample_rate_hint()

        elif kind == "done":
            d: QueueDoneMsg = payload
            self._running = False
            self._convert_btn.configure(state="normal")
            self._cancel_btn.configure(state="disabled")
            self._set_toolbar_enabled(True)
            self._progress.clear_workers()

            mins, secs = divmod(int(d.elapsed_s), 60)
            self._progress.log(
                f"Done — {d.succeeded} succeeded, {d.failed} failed, "
                f"{d.cancelled} cancelled  ({mins}m {secs}s)"
            )

            SummaryDialog(self, summary=d, bp_results=self._bp_results)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _on_controls_change(self) -> None:
        self._update_sample_rate_hint()

    def _update_sample_rate_hint(self) -> None:
        """Give the controls panel the most common source sample rate in the queue."""
        rates: list[int] = []
        for jid in self._queue_view.all_job_ids():
            probe = self._queue_view.get_probe(jid)
            if probe and probe.sample_rate:
                rates.append(probe.sample_rate)
        if rates:
            from collections import Counter
            most_common = Counter(rates).most_common(1)[0][0]
        else:
            most_common = 0
        self._controls.notify_source_rate(most_common)
