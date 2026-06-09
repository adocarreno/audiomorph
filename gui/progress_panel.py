"""Two-bar progress display + scrolling process log."""
from __future__ import annotations

import datetime
import tkinter as tk

import customtkinter as ctk


class ProgressPanel(ctk.CTkFrame):
    """
    Contains:
    - Current-file progress bar with label
    - Overall-queue progress bar with label
    - Scrolling log text box (read-only)
    """

    def __init__(self, parent, **kwargs) -> None:
        super().__init__(parent, **kwargs)
        self._build()

    def _build(self) -> None:
        # ── Current file bar ──
        row_cur = ctk.CTkFrame(self, fg_color="transparent")
        row_cur.pack(fill="x", padx=10, pady=(8, 2))

        ctk.CTkLabel(row_cur, text="File:", width=54, anchor="w").pack(side="left")
        self._bar_file = ctk.CTkProgressBar(row_cur)
        self._bar_file.pack(side="left", fill="x", expand=True, padx=(4, 8))
        self._bar_file.set(0)
        self._lbl_file = ctk.CTkLabel(row_cur, text="—", width=90, anchor="e")
        self._lbl_file.pack(side="left")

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

    def set_file_progress(self, percent: float, speed: str = "") -> None:
        frac = max(0.0, min(1.0, percent / 100.0))
        self._bar_file.set(frac)
        label = f"{percent:.0f}%"
        if speed:
            label += f"  {speed}"
        self._lbl_file.configure(text=label)

    def set_queue_progress(self, done: int, total: int) -> None:
        frac = done / total if total > 0 else 0.0
        self._bar_all.set(frac)
        self._lbl_all.configure(text=f"{done} / {total}")

    def reset(self) -> None:
        self._bar_file.set(0)
        self._bar_all.set(0)
        self._lbl_file.configure(text="—")
        self._lbl_all.configure(text="0 / 0")

    def log(self, text: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._log.configure(state="normal")
        self._log.insert("end", f"[{ts}]  {text}\n")
        self._log.see("end")
        self._log.configure(state="disabled")

    def clear_log(self) -> None:
        self._log.configure(state="normal")
        self._log.delete("1.0", "end")
        self._log.configure(state="disabled")
