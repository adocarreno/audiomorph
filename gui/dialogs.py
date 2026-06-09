"""Modal dialogs: FFmpeg missing, pre-flight report, end-of-run summary."""
from __future__ import annotations

import platform
import sys
import tkinter as tk
from pathlib import Path
from typing import Optional

import customtkinter as ctk

from audiomorph.engine.ffprobe import ValidationResult
from audiomorph.concurrency.pool import QueueDoneMsg


# ── FFmpeg / ffprobe missing ──────────────────────────────────────────────────

class FFmpegMissingDialog(ctk.CTkToplevel):
    """Blocking dialog shown when FFmpeg is not found on startup."""

    def __init__(self, parent: ctk.CTk) -> None:
        super().__init__(parent)
        self.title("FFmpeg Not Found")
        self.resizable(False, False)
        self.grab_set()          # block all other windows
        self.focus_set()

        hint = self._install_hint()

        ctk.CTkLabel(
            self, text="FFmpeg is required but was not found in PATH.",
            font=ctk.CTkFont(size=14, weight="bold"),
            wraplength=460,
        ).pack(padx=24, pady=(20, 6))

        ctk.CTkLabel(
            self,
            text=f"Install it with:\n\n{hint}\n\nor download from  ffmpeg.org",
            font=ctk.CTkFont(size=13),
            justify="left",
            wraplength=460,
        ).pack(padx=24, pady=6)

        ctk.CTkLabel(
            self,
            text="AudioMorph will run in read-only mode until FFmpeg is available.\n"
                 "Restart the app after installing.",
            text_color=("gray50", "gray60"),
            wraplength=460,
        ).pack(padx=24, pady=(4, 0))

        ctk.CTkButton(self, text="OK", command=self.destroy).pack(pady=16)

        self.after(100, self._center)

    @staticmethod
    def _install_hint() -> str:
        p = sys.platform
        if p == "darwin":
            return "brew install ffmpeg"
        if p == "win32":
            return "winget install ffmpeg"
        return "sudo apt install ffmpeg   # Debian/Ubuntu\nsudo dnf install ffmpeg   # Fedora"

    def _center(self) -> None:
        self.update_idletasks()
        pw, ph = self.master.winfo_width(), self.master.winfo_height()
        px, py = self.master.winfo_x(), self.master.winfo_y()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        self.geometry(f"{w}x{h}+{px + (pw - w)//2}+{py + (ph - h)//2}")


# ── Pre-flight report ─────────────────────────────────────────────────────────

class PreflightDialog(ctk.CTkToplevel):
    """
    Shows which files will be converted and which were excluded.
    Returns True (proceed) or False (abort) via .accepted attribute.
    Blocks until dismissed.
    """

    def __init__(
        self,
        parent,
        valid: list[ValidationResult],
        invalid: list[ValidationResult],
    ) -> None:
        super().__init__(parent)
        self.title("Pre-flight Check")
        self.geometry("640x480")
        self.grab_set()
        self.focus_set()
        self.accepted: bool = False
        self._build(valid, invalid)
        self.after(100, self._center)
        self.wait_window(self)   # block caller

    def _build(self, valid: list[ValidationResult], invalid: list[ValidationResult]) -> None:
        # Header
        summary = (
            f"{len(valid)} file(s) ready to convert"
            + (f",  {len(invalid)} excluded." if invalid else ".")
        )
        ctk.CTkLabel(
            self, text=summary,
            font=ctk.CTkFont(size=14, weight="bold"),
        ).pack(padx=16, pady=(14, 4))

        tab = ctk.CTkTabview(self)
        tab.pack(fill="both", expand=True, padx=12, pady=4)

        # ── Valid tab ──
        t_ok = tab.add(f"Ready ({len(valid)})")
        box_ok = ctk.CTkScrollableFrame(t_ok)
        box_ok.pack(fill="both", expand=True)
        for vr in valid:
            p = vr.probe
            detail = (
                f"{p.format_key}  {p.sample_rate} Hz  "
                f"{p.bit_depth or '?'}-bit  "
                f"{p.duration_s:.1f}s"
                if p else ""
            )
            ctk.CTkLabel(
                box_ok,
                text=f"{vr.path.name}   {detail}",
                anchor="w",
                font=ctk.CTkFont(size=12),
            ).pack(anchor="w", padx=8, pady=1)

        # ── Excluded tab ──
        if invalid:
            t_bad = tab.add(f"Excluded ({len(invalid)})")
            box_bad = ctk.CTkScrollableFrame(t_bad)
            box_bad.pack(fill="both", expand=True)
            for vr in invalid:
                ctk.CTkLabel(
                    box_bad,
                    text=f"{vr.path.name}  —  {vr.reason}",
                    anchor="w",
                    font=ctk.CTkFont(size=12),
                    text_color=("red3", "tomato"),
                ).pack(anchor="w", padx=8, pady=1)

        # ── Buttons ──
        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(fill="x", padx=12, pady=10)

        ctk.CTkButton(
            btn_frame, text="Cancel",
            fg_color=("gray75", "gray30"),
            command=self.destroy,
        ).pack(side="left", padx=4)

        if valid:
            ctk.CTkButton(
                btn_frame,
                text=f"Convert {len(valid)} file(s)",
                command=self._accept,
            ).pack(side="right", padx=4)

    def _accept(self) -> None:
        self.accepted = True
        self.destroy()

    def _center(self) -> None:
        self.update_idletasks()
        try:
            pw = self.master.winfo_width()
            ph = self.master.winfo_height()
            px = self.master.winfo_x()
            py = self.master.winfo_y()
            w, h = self.winfo_width(), self.winfo_height()
            self.geometry(f"{w}x{h}+{px + (pw - w)//2}+{py + (ph - h)//2}")
        except Exception:
            pass


# ── End-of-run summary ────────────────────────────────────────────────────────

class SummaryDialog(ctk.CTkToplevel):
    """Shows total/succeeded/failed/skipped, elapsed time, bit-perfect results."""

    def __init__(
        self,
        parent,
        summary: QueueDoneMsg,
        bp_results: list[tuple[str, bool, str]],  # (filename, match, msg)
    ) -> None:
        super().__init__(parent)
        self.title("Conversion Complete")
        self.resizable(False, False)
        self.grab_set()
        self.focus_set()
        self._build(summary, bp_results)
        self.after(100, self._center)

    def _build(
        self,
        s: QueueDoneMsg,
        bp: list[tuple[str, bool, str]],
    ) -> None:
        mins, secs = divmod(int(s.elapsed_s), 60)
        elapsed_str = f"{mins}m {secs}s" if mins else f"{secs}s"

        ctk.CTkLabel(
            self, text="Run complete",
            font=ctk.CTkFont(size=16, weight="bold"),
        ).pack(padx=24, pady=(18, 8))

        stats = (
            f"Total: {s.total}    "
            f"Succeeded: {s.succeeded}    "
            f"Failed: {s.failed}    "
            f"Cancelled: {s.cancelled}    "
            f"Elapsed: {elapsed_str}"
        )
        ctk.CTkLabel(self, text=stats, font=ctk.CTkFont(size=13)).pack(padx=24)

        if bp:
            ctk.CTkLabel(
                self, text="Bit-perfect results:",
                font=ctk.CTkFont(size=13, weight="bold"),
            ).pack(padx=24, pady=(14, 2))
            box = ctk.CTkScrollableFrame(self, height=120)
            box.pack(fill="x", padx=16, pady=4)
            for fname, match, msg in bp:
                color = ("green4", "lime green") if match else ("red3", "tomato")
                ctk.CTkLabel(
                    box,
                    text=f"{'✓' if match else '✗'}  {fname}  —  {msg}",
                    text_color=color,
                    anchor="w",
                    font=ctk.CTkFont(size=12),
                ).pack(anchor="w", padx=6, pady=1)

        ctk.CTkButton(self, text="Close", command=self.destroy).pack(pady=16)

    def _center(self) -> None:
        self.update_idletasks()
        try:
            pw = self.master.winfo_width()
            ph = self.master.winfo_height()
            px = self.master.winfo_x()
            py = self.master.winfo_y()
            w, h = self.winfo_reqwidth(), self.winfo_reqheight()
            self.geometry(f"{w}x{h}+{px + (pw - w)//2}+{py + (ph - h)//2}")
        except Exception:
            pass
