"""
Entry point.

Works however it is invoked:

    python3 -m audiomorph          # from the parent directory
    python3 audiomorph             # running the package directory itself
    python3 audiomorph/__main__.py # running this file directly
    audiomorph                     # after `pip install .`

The first form puts the parent directory on sys.path so `import audiomorph`
resolves. The others put *this* directory there instead, which does not, so
the parent is added below before anything else is imported.

This runs at module level rather than inside main() on purpose: under the
"spawn" start method each worker re-executes this file to rebuild __main__,
and it needs the same sys.path before it can unpickle a ConversionJob.
"""
import multiprocessing
import sys
from pathlib import Path

# ── Make `audiomorph` importable regardless of how we were started ────────────
_PKG_DIR = Path(__file__).resolve().parent
_PARENT = str(_PKG_DIR.parent)

if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)

# Running the package directory directly leaves it on sys.path too, which
# shadows stdlib-adjacent names with our own submodules (engine, gui, ...).
_SELF = str(_PKG_DIR)
if _SELF in sys.path and _PARENT in sys.path:
    sys.path.remove(_SELF)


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
