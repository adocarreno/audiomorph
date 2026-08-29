"""Entry point: python -m audiomorph"""
import multiprocessing
import sys


def main() -> int:
    # Required for frozen executables on Windows; harmless elsewhere.
    multiprocessing.freeze_support()

    # spawn everywhere. Forking on Linux would duplicate a live Tk interpreter
    # and share its X11 socket with the children — a known source of hangs and
    # protocol errors. Workers import no GUI code, so spawn costs us nothing.
    multiprocessing.set_start_method("spawn", force=True)

    from audiomorph.gui.app import run
    return run()


if __name__ == "__main__":
    sys.exit(main())
