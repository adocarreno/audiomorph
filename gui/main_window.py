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
from audiomorph.engine.ffprobe import validate_files
from audiomorph.engine.formats import DEST_FORMATS, FORMATS

from .controls import ControlsPanel
from .dialogs import PreflightDialog, SummaryDialog
from .progress_panel import ProgressPanel
from .queue_view import QueueView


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

        self._build_layout()
        self.after(50, self._poll)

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

        ctk.CTkButton(bar, text="+ Add Files",  width=100, command=self._add_files).pack(side="left", padx=4)
        ctk.CTkButton(bar, text="+ Add Folder", width=110, command=self._add_folder).pack(side="left", padx=4)
        ctk.CTkButton(
            bar, text="Remove Selected", width=130,
            fg_color=("gray70", "gray30"),
            command=self._remove_selected,
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            bar, text="Clear All", width=90,
            fg_color=("gray70", "gray30"),
            command=self._clear_queue,
        ).pack(side="left", padx=4)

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
        folder = filedialog.askdirectory(title="Add folder")
        if not folder:
            return
        exts = {".wav", ".flac", ".ape", ".aiff", ".aif", ".aifc", ".m4a", ".mp3", ".ogg", ".opus"}
        paths = [p for p in Path(folder).rglob("*") if p.suffix.lower() in exts]
        if paths:
            self._enqueue_paths(paths)

    def _enqueue_paths(self, paths: list[Path]) -> None:
        results = validate_files(paths)
        added = self._queue_view.add_files(results)
        valid_count = len(added)
        invalid = [r for r in results if not r.valid]
        if invalid:
            self._progress.log(
                f"Skipped {len(invalid)} file(s): "
                + ", ".join(f"{r.path.name} ({r.reason})" for r in invalid[:5])
                + ("…" if len(invalid) > 5 else "")
            )
        if valid_count:
            self._progress.log(f"Added {valid_count} file(s) to queue.")
        self._update_sample_rate_hint()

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
        vr_invalid: list[ValidationResult] = []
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
                and bit_depth == (probe.bit_depth or bit_depth)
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
            )
            jobs.append((job, jid))

        if not jobs:
            return

        # Reset UI state.
        self._running = True
        self._total_jobs = len(jobs)
        self._done_jobs = 0
        self._bp_results = []
        self._progress.reset()
        self._progress.clear_log()
        self._progress.log(f"Starting {self._total_jobs} job(s) → {outdir}")
        self._convert_btn.configure(state="disabled")
        self._cancel_btn.configure(state="normal")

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
        self.after(50, self._poll)

    def _dispatch(self, kind: str, payload) -> None:
        if kind == "progress":
            msg: ProgressMsg = payload
            self._progress.set_file_progress(msg.percent, msg.speed)

        elif kind == "log":
            self._progress.log(payload)

        elif kind == "result":
            r: JobResult = payload
            if r.status in (JobStatus.SUCCESS, JobStatus.FAILED, JobStatus.CANCELLED):
                self._done_jobs += 1
                self._progress.set_queue_progress(self._done_jobs, self._total_jobs)
                if r.status == JobStatus.SUCCESS:
                    self._progress.set_file_progress(100.0)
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

        elif kind == "done":
            d: QueueDoneMsg = payload
            self._running = False
            self._convert_btn.configure(state="normal")
            self._cancel_btn.configure(state="disabled")
            self._progress.set_file_progress(0.0)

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
