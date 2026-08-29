"""Two-bar progress display + scrolling process log."""
from __future__ import annotations

import datetime
import tkinter as tk

import customtkinter as ctk

# Trim the log above this many lines.
_MAX_LOG_LINES = 2000


class ProgressPanel(ctk.CTkFrame):
    """
    Contains:
    - Current-file progress bar with label
    - Overall-queue progress bar with label
    - Scrolling log text box (read-only)
    """

    def __init__(self, parent, **kwargs) -> None:
        super().__init__(parent, **kwargs)
        self._pending: list[str] = []
        self._build()

    def _build(self) -> None:
        # ── Current file bar ──
        row_cur = ctk.CTkFrame(self, fg_color="transparent")
        row_cur.pack(fill="x", padx=10, pady=(8, 2))

        # One row per worker. A single shared bar was driven by whichever
        # worker reported last, so it jumped between unrelated conversions and
        # meant nothing; taking the maximum instead is no more honest.
        self._worker_rows: dict[int, tuple] = {}
        self._worker_box = row_cur
        row_cur.configure(fg_color="transparent")

        # ── Overall bar ──
        row_all = ctk.CTkFrame(self, fg_color="transparent")
        row_all.pack(fill="x", padx=10, pady=(2, 6))

        ctk.CTkLabel(row_all, text="Queue:", width=54, anchor="w").pack(side="left")
        self._bar_all = ctk.CTkProgressBar(row_all)
        self._bar_all.pack(side="left", fill="x", expand=True, padx=(4, 8))
        self._bar_all.set(0)
        self._lbl_all = ctk.CTkLabel(row_all, text="0 / 0", width=90, anchor="e")
        self._lbl_all.pack(side="left")

        # ── Log ──
        log_frame = ctk.CTkFrame(self, fg_color="transparent")
        log_frame.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        ctk.CTkLabel(log_frame, text="Log", anchor="w").pack(anchor="w")
        self._log = ctk.CTkTextbox(log_frame, height=130, state="disabled", wrap="word")
        self._log.pack(fill="both", expand=True)

    # ── Public update methods (call from main thread only) ────────────────────

    def set_worker_progress(self, rows: dict) -> None:
        """
        Paint one bar per active worker.

        *rows* maps a slot index to (name, percent, speed). Slots are reused,
        so bars stay put instead of reshuffling as jobs finish.
        """
        for slot in sorted(rows):
            name, percent, speed = rows[slot]
            if slot not in self._worker_rows:
                self._worker_rows[slot] = self._make_worker_row()
            lbl_name, bar, lbl_pct = self._worker_rows[slot]
            lbl_name.configure(text=_ellipsize(name, 34))
            bar.set(max(0.0, min(1.0, percent / 100.0)))
            lbl_pct.configure(text=f"{percent:3.0f}%  {speed}" if speed
                              else f"{percent:3.0f}%")

        # Blank any row whose worker has gone idle.
        for slot, (lbl_name, bar, lbl_pct) in self._worker_rows.items():
            if slot not in rows:
                lbl_name.configure(text="—")
                bar.set(0)
                lbl_pct.configure(text="")

    def _make_worker_row(self):
        row = ctk.CTkFrame(self._worker_box, fg_color="transparent")
        row.pack(fill="x", pady=1)
        lbl_name = ctk.CTkLabel(row, text="—", width=250, anchor="w",
                                font=ctk.CTkFont(size=11))
        lbl_name.pack(side="left")
        bar = ctk.CTkProgressBar(row, height=8)
        bar.pack(side="left", fill="x", expand=True, padx=(6, 8))
        bar.set(0)
        lbl_pct = ctk.CTkLabel(row, text="", width=96, anchor="e",
                               font=ctk.CTkFont(size=11))
        lbl_pct.pack(side="left")
        return lbl_name, bar, lbl_pct

    def clear_workers(self) -> None:
        for lbl_name, bar, lbl_pct in self._worker_rows.values():
            lbl_name.configure(text="—")
            bar.set(0)
            lbl_pct.configure(text="")

    def set_queue_progress(self, done: int, total: int) -> None:
        frac = done / total if total > 0 else 0.0
        self._bar_all.set(frac)
        self._lbl_all.configure(text=f"{done} / {total}")

    def reset(self) -> None:
        self._bar_all.set(0)
        self._lbl_all.configure(text="0 / 0")
        self.clear_workers()

    def log(self, text: str) -> None:
        """Queue one line. Written to the widget by flush_log() once per tick."""
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._pending.append(f"[{ts}]  {text}")

    def flush_log(self) -> None:
        """
        Write queued lines in one go.

        Each line used to cost two state toggles, an insert and a see() —
        about 1.4 ms of main-thread time. Over a 1000-file run that is several
        seconds of jank, and the buffer grew without limit.
        """
        if not self._pending:
            return
        block, self._pending = "\n".join(self._pending) + "\n", []

        self._log.configure(state="normal")
        self._log.insert("end", block)

        # Keep the buffer bounded; a long run otherwise fills it with megabytes.
        line_count = int(self._log.index("end-1c").split(".")[0])
        if line_count > _MAX_LOG_LINES:
            self._log.delete("1.0", f"{line_count - _MAX_LOG_LINES}.0")

        self._log.see("end")
        self._log.configure(state="disabled")

    def clear_log(self) -> None:
        self._pending = []
        self._log.configure(state="normal")
        self._log.delete("1.0", "end")
        self._log.configure(state="disabled")


def _ellipsize(text: str, limit: int) -> str:
    return text if len(text) <= limit else "…" + text[-(limit - 1):]
