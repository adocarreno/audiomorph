"""
Conversion controls panel.

Dynamically shows/hides controls based on the selected destination format:
- Lossless: bit depth, sample rate, compression level
- Lossy:    sample rate, mode toggle (CBR/VBR), bitrate or quality
- All:      workers slider, bit-perfect checkbox (lossless-only)
"""
from __future__ import annotations

import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

from . import settings
from audiomorph.engine.formats import (
    DEST_FORMATS, FormatSpec, STANDARD_SAMPLE_RATES, resolve_sample_rate,
)

# The segmented button compares by label, so these strings are the single
# source of truth. Seeding the variable with anything else (it used to be
# "cbr") matches neither segment, leaving both getters returning None and
# the encoder silently falling back to the format default bitrate.
_MODE_CBR = "CBR Bitrate"
_MODE_VBR = "VBR Quality"


class ControlsPanel(ctk.CTkScrollableFrame):
    """Left-side panel housing all per-job conversion parameters."""

    def __init__(self, parent, on_change: Optional[Callable] = None, **kwargs) -> None:
        super().__init__(parent, label_text="Conversion Settings", **kwargs)
        self._on_change = on_change or (lambda: None)
        self._current_source_rate: int = 0   # set by the queue to warn on upsample

        self._build()
        self._refresh_controls()
        self._restore(settings.load())

    # ── Build ─────────────────────────────────────────────────────────────────

    def _build(self) -> None:
        pad = {"padx": 10, "pady": 4}
        lbl_font = ctk.CTkFont(size=12)

        # ── Destination format ──
        ctk.CTkLabel(self, text="Destination Format", font=lbl_font).pack(anchor="w", **pad)
        dest_keys = list(DEST_FORMATS.keys())
        # Explicit label → key map. This used to be seeded with a *key* and
        # resolved by comparing labels, which worked only because WAV's key and
        # label happen to be identical; renaming a label or reordering the
        # catalogue would have silently changed the destination format.
        self._label_to_key = {DEST_FORMATS[k].label: k for k in dest_keys}
        self._fmt_var = tk.StringVar(value=DEST_FORMATS[dest_keys[0]].label)
        self._fmt_menu = ctk.CTkOptionMenu(
            self, values=[DEST_FORMATS[k].label for k in dest_keys],
            variable=self._fmt_var,
            command=self._on_fmt_change,
        )
        self._fmt_menu.pack(fill="x", **pad)
        # Keep a parallel list of keys in the same order as the menu values.
        self._dest_keys = dest_keys

        self._sep()

        # ── Bit depth ──
        self._bd_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._bd_frame.pack(fill="x", **pad)
        ctk.CTkLabel(self._bd_frame, text="Bit Depth", font=lbl_font).pack(anchor="w")
        self._bd_var = tk.StringVar(value="16")
        self._bd_menu = ctk.CTkOptionMenu(
            self._bd_frame, values=["16", "24", "32"],
            variable=self._bd_var,
            command=lambda _: self._on_change(),
        )
        self._bd_menu.pack(fill="x")

        # ── Sample rate ──
        self._sr_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._sr_frame.pack(fill="x", **pad)
        ctk.CTkLabel(self._sr_frame, text="Sample Rate (Hz)", font=lbl_font).pack(anchor="w")
        sr_values = [str(r) for r in STANDARD_SAMPLE_RATES]
        self._sr_var = tk.StringVar(value="44100")
        self._sr_menu = ctk.CTkOptionMenu(
            self._sr_frame, values=sr_values,
            variable=self._sr_var,
            command=self._on_sr_change,
        )
        self._sr_menu.pack(fill="x")
        self._upsample_lbl = ctk.CTkLabel(
            self._sr_frame,
            text="Warning: upsampling adds no information",
            text_color=("orange3", "orange"),
            font=ctk.CTkFont(size=11),
        )
        # Packed dynamically.

        # ── Compression level ──
        self._comp_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._comp_frame.pack(fill="x", **pad)
        self._comp_hdr = ctk.CTkLabel(self._comp_frame, text="Compression Level: 5", font=lbl_font)
        self._comp_hdr.pack(anchor="w")
        self._comp_slider = ctk.CTkSlider(
            self._comp_frame, from_=0, to=12, number_of_steps=12,
            command=self._on_comp_change,
        )
        self._comp_slider.set(5)
        self._comp_slider.pack(fill="x")

        self._sep()

        # ── Lossy mode toggle ──
        self._mode_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._mode_frame.pack(fill="x", **pad)
        ctk.CTkLabel(self._mode_frame, text="Encoding Mode", font=lbl_font).pack(anchor="w")
        self._mode_var = tk.StringVar(value=_MODE_CBR)
        self._mode_seg = ctk.CTkSegmentedButton(
            self._mode_frame,
            values=[_MODE_CBR, _MODE_VBR],
            variable=self._mode_var,
            command=self._on_mode_change,
        )
        self._mode_seg.pack(fill="x")

        # ── CBR bitrate ──
        self._br_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._br_frame.pack(fill="x", **pad)
        ctk.CTkLabel(self._br_frame, text="Bitrate (kbps)", font=lbl_font).pack(anchor="w")
        self._br_var = tk.StringVar(value="320")
        self._br_menu = ctk.CTkOptionMenu(
            self._br_frame, values=["320"],
            variable=self._br_var,
            command=lambda _: self._on_change(),
        )
        self._br_menu.pack(fill="x")

        # ── VBR quality ──
        self._q_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._q_frame.pack(fill="x", **pad)
        self._q_hdr = ctk.CTkLabel(self._q_frame, text="VBR Quality: 0", font=lbl_font)
        self._q_hdr.pack(anchor="w")
        self._q_slider = ctk.CTkSlider(
            self._q_frame, from_=0, to=9, number_of_steps=9,
            command=self._on_quality_change,
        )
        self._q_slider.set(0)
        self._q_slider.pack(fill="x")

        self._sep()

        # ── Bit-perfect verify ──
        self._bp_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._bp_frame.pack(fill="x", **pad)
        self._bp_var = tk.BooleanVar(value=False)
        self._bp_cb = ctk.CTkCheckBox(
            self._bp_frame,
            text="Verify bit-perfect (lossless only)",
            variable=self._bp_var,
            command=self._on_change,
        )
        self._bp_cb.pack(anchor="w")

        self._art_var = tk.BooleanVar(value=True)
        self._art_cb = ctk.CTkCheckBox(
            self._bp_frame,
            text="Include cover art",
            variable=self._art_var,
            command=self._on_change,
        )
        self._art_cb.pack(anchor="w", pady=(6, 0))
        self._art_hint = ctk.CTkLabel(
            self._bp_frame,
            text="",
            text_color=("gray50", "gray60"),
            font=ctk.CTkFont(size=11),
            justify="left",
        )
        self._art_hint.pack(anchor="w")

        self._tree_var = tk.BooleanVar(value=True)
        self._tree_cb = ctk.CTkCheckBox(
            self._bp_frame,
            text="Preserve folder structure",
            variable=self._tree_var,
            command=self._on_change,
        )
        self._tree_cb.pack(anchor="w", pady=(6, 0))

        self._sep()

        # ── Worker count ──
        ctk.CTkLabel(self, text="Concurrent Workers", font=lbl_font).pack(anchor="w", **pad)
        import os
        default_workers = max(1, min(os.cpu_count() or 2, 8))
        self._workers_hdr = ctk.CTkLabel(
            self, text=f"Workers: {default_workers}", font=lbl_font
        )
        self._workers_hdr.pack(anchor="w", padx=10)
        self._workers_var = tk.IntVar(value=default_workers)
        self._workers_slider = ctk.CTkSlider(
            self, from_=1, to=max(16, default_workers),
            number_of_steps=max(15, default_workers - 1),
            variable=self._workers_var,
            command=self._on_workers_change,
        )
        self._workers_slider.pack(fill="x", **pad)

    # ── Persistence ───────────────────────────────────────────────────────────

    def snapshot(self) -> dict:
        """Current settings, for storing between sessions."""
        return {
            "format": self.get_dest_format_key(),
            "bit_depth": self._bd_var.get(),
            "sample_rate": self._sr_var.get(),
            "mode": self._mode_var.get(),
            "bitrate": self._br_var.get(),
            "workers": int(self._workers_var.get()),
            "verify_bit_perfect": bool(self._bp_var.get()),
            "embed_cover_art": bool(self._art_var.get()),
            "preserve_tree": bool(self._tree_var.get()),
        }

    def _restore(self, data: dict) -> None:
        """Apply stored settings, ignoring anything stale or invalid."""
        if not data:
            return

        key = data.get("format")
        if key in DEST_FORMATS:
            self._fmt_var.set(DEST_FORMATS[key].label)
            self._refresh_controls()          # rebuilds the dependent menus

        spec = self._current_spec()
        depth = data.get("bit_depth")
        if spec and depth and int(depth) in spec.bit_depths:
            self._bd_var.set(str(depth))

        rate = data.get("sample_rate")
        if spec and rate:
            allowed = spec.supported_rates or STANDARD_SAMPLE_RATES
            if int(rate) in allowed:
                self._sr_var.set(str(rate))

        mode = data.get("mode")
        if mode in (_MODE_CBR, _MODE_VBR):
            self._mode_var.set(mode)
            self._mode_seg.set(mode)
            self._refresh_lossy_mode()

        bitrate = data.get("bitrate")
        if spec and bitrate and int(bitrate) in spec.bitrate_options:
            self._br_var.set(str(bitrate))

        for field, var in (("verify_bit_perfect", self._bp_var),
                           ("embed_cover_art", self._art_var),
                           ("preserve_tree", self._tree_var)):
            if isinstance(data.get(field), bool):
                var.set(data[field])

        workers = data.get("workers")
        if isinstance(workers, int) and 1 <= workers <= 16:
            self._workers_var.set(workers)
            self._workers_hdr.configure(text=f"Workers: {workers}")

        self._refresh_cover_art_state()
        self._refresh_upsample_warning()

    def _sep(self) -> None:
        ctk.CTkFrame(self, height=1, fg_color=("gray70", "gray35")).pack(
            fill="x", padx=8, pady=6
        )

    # ── Control callbacks ─────────────────────────────────────────────────────

    def _on_fmt_change(self, _label: str) -> None:
        self._refresh_controls()
        self._on_change()

    def _on_sr_change(self, _val: str) -> None:
        self._refresh_upsample_warning()
        self._on_change()

    def _on_comp_change(self, val: float) -> None:
        self._comp_hdr.configure(text=f"Compression Level: {int(val)}")
        self._on_change()

    def _on_mode_change(self, _val: str) -> None:
        self._refresh_lossy_mode()
        self._on_change()

    def _on_quality_change(self, val: float) -> None:
        spec = self._current_spec()
        if spec is None:
            return
        # Snap to step.
        step = spec.quality_step
        snapped = round(round(val / step) * step, 6)
        self._q_hdr.configure(text=f"{spec.quality_label}: {snapped:.1f}")
        self._on_change()

    def _on_workers_change(self, val: float) -> None:
        n = int(val)
        self._workers_hdr.configure(text=f"Workers: {n}")
        self._on_change()

    # ── Dynamic show/hide ─────────────────────────────────────────────────────

    def _refresh_controls(self) -> None:
        spec = self._current_spec()
        if spec is None:
            return

        if spec.lossless:
            self._show(self._bd_frame, bool(spec.bit_depths))
            self._show(self._sr_frame, True)
            self._show(self._comp_frame, spec.has_compression)
            self._show(self._mode_frame, False)
            self._show(self._br_frame, False)
            self._show(self._q_frame, False)
            self._bp_cb.configure(state="normal")

            # Update compression range.
            if spec.has_compression:
                self._comp_slider.configure(
                    from_=spec.compression_min,
                    to=spec.compression_max,
                    number_of_steps=spec.compression_max - spec.compression_min,
                )
                self._comp_slider.set(spec.compression_default)
                self._comp_hdr.configure(
                    text=f"Compression Level: {spec.compression_default}"
                )

            # Update bit-depth options.
            if spec.bit_depths:
                self._bd_menu.configure(values=[str(d) for d in spec.bit_depths])
                self._bd_var.set(str(spec.default_bit_depth))

        else:
            self._show(self._bd_frame, False)
            self._show(self._sr_frame, True)
            self._show(self._comp_frame, False)
            self._show(self._mode_frame, spec.has_bitrate or spec.has_quality)
            # Opus has bitrate but no quality.
            if not spec.has_quality:
                self._mode_var.set(_MODE_CBR)
                self._mode_seg.set(_MODE_CBR)
                self._mode_seg.configure(state="disabled")
            else:
                self._mode_seg.configure(state="normal")
            self._bp_cb.configure(state="disabled")
            self._bp_var.set(False)

            # Update bitrate options.
            if spec.has_bitrate:
                br_vals = [str(b) for b in spec.bitrate_options]
                self._br_menu.configure(values=br_vals)
                self._br_var.set(str(spec.default_bitrate))

            # Update quality range.
            if spec.has_quality:
                steps = int((spec.quality_max - spec.quality_min) / spec.quality_step)
                self._q_slider.configure(
                    from_=spec.quality_min,
                    to=spec.quality_max,
                    number_of_steps=max(1, steps),
                )
                self._q_slider.set(spec.quality_default)
                self._q_hdr.configure(
                    text=f"{spec.quality_label}: {spec.quality_default:.1f}"
                )

            self._refresh_lossy_mode()

        self._refresh_sample_rates()
        self._refresh_cover_art_state()
        self._refresh_upsample_warning()

    def _refresh_sample_rates(self) -> None:
        """Offer only rates this encoder accepts; snap an illegal carry-over."""
        spec = self._current_spec()
        if spec is None:
            return
        rates = spec.supported_rates or STANDARD_SAMPLE_RATES
        self._sr_menu.configure(values=[str(r) for r in sorted(rates)])
        try:
            current = int(self._sr_var.get())
        except ValueError:
            current = spec.default_bit_depth and 44_100 or 44_100
        snapped = resolve_sample_rate(spec, current)
        if snapped != current:
            self._sr_var.set(str(snapped))

    def _refresh_cover_art_state(self) -> None:
        spec = self._current_spec()
        if spec is None:
            return
        # Every format does *something* with art, so the control always applies:
        # embeddable formats carry it inside the file, the rest get a copy of
        # the image alongside the output.
        self._art_cb.configure(state="normal")
        if spec.cover_art:
            self._art_hint.configure(
                text="Embedded from the file's own art, else\n"
                     "cover/folder/front image in its folder")
        else:
            self._art_hint.configure(
                text=f"{spec.label} cannot embed art — the image is\n"
                     f"copied into the output folder instead")

    def _refresh_lossy_mode(self) -> None:
        spec = self._current_spec()
        if spec is None or spec.lossless:
            return
        cbr_mode = (self._mode_var.get() == _MODE_CBR)
        self._show(self._br_frame, cbr_mode and spec.has_bitrate)
        self._show(self._q_frame, (not cbr_mode) and spec.has_quality)

    def _refresh_upsample_warning(self) -> None:
        if self._current_source_rate <= 0:
            self._upsample_lbl.pack_forget()
            return
        try:
            dest_rate = int(self._sr_var.get())
        except ValueError:
            return
        if dest_rate > self._current_source_rate:
            self._upsample_lbl.pack(anchor="w")
        else:
            self._upsample_lbl.pack_forget()

    @staticmethod
    def _show(widget, visible: bool) -> None:
        if visible:
            widget.pack(fill="x", padx=10, pady=4)
        else:
            widget.pack_forget()

    # ── Public getters ────────────────────────────────────────────────────────

    def get_dest_format_key(self) -> str:
        return self._label_to_key.get(self._fmt_var.get(), self._dest_keys[0])

    def get_bit_depth(self) -> int:
        try:
            return int(self._bd_var.get())
        except ValueError:
            return 16

    def get_sample_rate(self) -> int:
        try:
            return int(self._sr_var.get())
        except ValueError:
            return 44_100

    def get_compression_level(self) -> Optional[int]:
        spec = self._current_spec()
        if spec and spec.has_compression:
            return int(self._comp_slider.get())
        return None

    def get_bitrate_kbps(self) -> Optional[int]:
        spec = self._current_spec()
        if spec and spec.has_bitrate and self._mode_var.get() == _MODE_CBR:
            try:
                return int(self._br_var.get())
            except ValueError:
                return spec.default_bitrate
        return None

    def get_quality(self) -> Optional[float]:
        spec = self._current_spec()
        if spec and spec.has_quality and self._mode_var.get() == _MODE_VBR:
            return float(self._q_slider.get())
        return None

    def get_verify_bit_perfect(self) -> bool:
        return bool(self._bp_var.get())

    def get_embed_cover_art(self) -> bool:
        return bool(self._art_var.get())

    def get_preserve_tree(self) -> bool:
        return bool(self._tree_var.get())

    def get_workers(self) -> int:
        return max(1, int(self._workers_var.get()))

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _current_spec(self) -> Optional[FormatSpec]:
        key = self.get_dest_format_key()
        return DEST_FORMATS.get(key)

    def notify_source_rate(self, rate: int) -> None:
        """Called by main window when the user's selection changes source rate."""
        self._current_source_rate = rate
        self._refresh_upsample_warning()
