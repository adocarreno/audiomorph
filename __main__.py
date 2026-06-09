"""Entry point: python -m audiomorph"""
import multiprocessing
import sys


def main() -> int:
    # Required for frozen executables on Windows; harmless elsewhere.
    multiprocessing.freeze_support()

    # spawn is the safe default on macOS/Windows; explicit here for clarity.
    if sys.platform != "linux":
        multiprocessing.set_start_method("spawn", force=True)

    from audiomorph.gui.app import run
    return run()


if __name__ == "__main__":
    sys.exit(main())
