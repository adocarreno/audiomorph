"""
Guards for the two defects that caused real damage.

Both are cheap enough to run every time, and both would have caught the
original bugs on the first commit.
"""
import multiprocessing
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import needs_ffmpeg
from audiomorph.engine.convert import ConversionJob, reserve_dest
from audiomorph.engine.ffprobe import ProbeResult


def _probe(path):
    return ProbeResult(path=path, codec_name="flac", format_key="FLAC",
                       duration_s=1.0, sample_rate=48_000, bit_depth=24,
                       channels=2, bit_rate_kbps=900)


class TestDestinationRace:
    """
    C1. `while candidate.exists()` let two workers claim the same name, so one
    conversion overwrote the other and both reported success. A 12-job run
    across 8 workers produced 4 files.
    """

    def test_colliding_names_all_get_distinct_paths(self, tmp_path):
        src = tmp_path / "01 - Intro.flac"
        src.write_bytes(b"x")
        jobs = [ConversionJob(source_path=src, dest_dir=tmp_path / "out",
                              dest_format_key="WAV", probe=_probe(src))
                for _ in range(200)]
        paths = [reserve_dest(j) for j in jobs]
        assert len(set(paths)) == 200, "reserve_dest handed out a duplicate"
        assert all(p.exists() for p in paths), "reservation left no placeholder"

    def test_reservation_is_atomic_across_processes(self, tmp_path):
        """The claim must hold when several processes race for one name."""
        src = tmp_path / "track.flac"
        src.write_bytes(b"x")
        out = tmp_path / "out"

        with multiprocessing.Pool(4) as pool:
            paths = pool.map(
                _reserve_worker,
                [(str(src), str(out))] * 120,
            )
        assert len(set(paths)) == 120, "two processes claimed the same path"


def _reserve_worker(args):
    src, out = args
    src = Path(src)
    job = ConversionJob(source_path=src, dest_dir=Path(out),
                        dest_format_key="WAV", probe=_probe(src))
    return str(reserve_dest(job))


class TestQueueShutdown:
    """
    F1. The whole queue was loaded into an unbounded mp.Queue up front. Past
    ~500 jobs the pickled payload overran the pipe buffer, the feeder thread
    blocked, and the interpreter could never shut down.
    """

    @pytest.mark.parametrize("n_jobs", [600, 1200])
    def test_large_queue_cancels_and_exits(self, n_jobs, tmp_path):
        script = tmp_path / "run.py"
        script.write_text(_SHUTDOWN_SCRIPT)
        env = dict(os.environ)
        repo_parent = str(Path(__file__).resolve().parents[2])
        env["PYTHONPATH"] = repo_parent + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run(
            [sys.executable, str(script), str(n_jobs), str(tmp_path)],
            capture_output=True, text=True, timeout=90, env=env,
        )
        assert proc.returncode == 0, f"process did not exit cleanly: {proc.stderr[-400:]}"
        assert "ACCOUNTED" in proc.stdout, proc.stdout


_SHUTDOWN_SCRIPT = '''
import multiprocessing, sys, time
from pathlib import Path

def main():
    from audiomorph.concurrency.pool import ConversionPool
    from audiomorph.engine.convert import ConversionJob
    from audiomorph.engine.ffprobe import ProbeResult

    n, tmp = int(sys.argv[1]), Path(sys.argv[2])
    src = tmp / "missing.flac"      # never converted; we only exercise the queue
    probe = ProbeResult(path=src, codec_name="flac", format_key="FLAC",
                        duration_s=1.0, sample_rate=48000, bit_depth=24,
                        channels=2, bit_rate_kbps=900)
    jobs = [(ConversionJob(source_path=src, dest_dir=tmp / "out",
                           dest_format_key="WAV", probe=probe,
                           embed_cover_art=False), i) for i in range(n)]
    done = []
    pool = ConversionPool(max_workers=4, on_progress=lambda m: None,
                          on_log=lambda t: None, on_result=lambda r: None,
                          on_done=done.append)
    pool.submit_and_start(jobs)
    pool.cancel()
    t0 = time.time()
    while not done and time.time() - t0 < 60:
        time.sleep(0.05)
    assert done, "on_done never fired"
    d = done[0]
    # Every job must carry a terminal status or the progress bar stalls (C5).
    assert d.succeeded + d.failed + d.cancelled == n, (
        f"{d.succeeded + d.failed + d.cancelled} of {n} accounted for")
    print("ACCOUNTED")

if __name__ == "__main__":
    multiprocessing.set_start_method("spawn", force=True)
    main()
'''
