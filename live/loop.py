"""One long GitHub job: keep the public link live for hours, then hand over to the next job.

GitHub's own timer proved unreliable, so each job starts its successor (see .github/workflows/live.yml). A pass
every EVERY_MIN minutes: where every train is -> snapshot -> `live` branch. The state (about 50 MB) is saved every
SAVE_MIN minutes and at the end; a crash loses at most that, and the feed re-reads the last 3 days anyway.
Ends after RUN_H hours or at 03:00 IST, whichever is first: at 03:00 the nightly relearn takes the next turn.

    python live/loop.py            # prints the workflow to start next on the last line
    python live/loop.py --check    # self-check of the timing rules
"""
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
IST = timezone(timedelta(hours=5, minutes=30))
RUN_H, EVERY_MIN, SAVE_MIN, RELEARN_HOUR = 5, 10, 120, 3


def end_of(start: datetime) -> tuple[datetime, str]:
    """When this job stops, and which workflow runs next."""
    night = start.replace(hour=RELEARN_HOUR, minute=0, second=0, microsecond=0)
    if night <= start:
        night += timedelta(days=1)
    full = start + timedelta(minutes=float(os.environ.get("RUN_MIN") or RUN_H * 60))  # RUN_MIN: short test runs
    return (night, "relearn.yml") if night <= full else (full, "live.yml")


def run(*cmd, limit: int) -> bool:
    """One step; a failure or a hang is reported, never fatal: the next pass tries again."""
    try:
        r = subprocess.run([sys.executable, *cmd], cwd=ROOT, timeout=limit, capture_output=True, text=True)
    except subprocess.TimeoutExpired:
        print(f"  {' '.join(cmd)}: no answer after {limit} s", flush=True)
        return False
    tail = ((r.stdout + r.stderr).strip().splitlines() or ["(no output)"])[-1]
    print(f"  {' '.join(cmd)}: {'ok' if r.returncode == 0 else 'FAILED'}: {tail[-200:]}", flush=True)
    return r.returncode == 0


def site(server):
    """The website the feed reports to: started if it is not running."""
    if server is None or server.poll() is not None:
        server = subprocess.Popen([sys.executable, "-m", "flask", "--app", "app", "run", "--port", "5000"], cwd=ROOT,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        try:
            urllib.request.urlopen("http://127.0.0.1:5000/docs", timeout=30)
            break
        except OSError:
            time.sleep(2)
    return server


def main():
    start = datetime.now(IST)
    end, following = end_of(start)
    print(f"running until {end:%d %b %H:%M} IST, then {following}", flush=True)
    server, saved, dirty = None, time.monotonic(), False
    while datetime.now(IST) < end:
        began = time.monotonic()
        print(f"{datetime.now(IST):%H:%M} pass", flush=True)
        server = site(server)
        dirty |= run("live/feed.py", "live", "--once", limit=480)
        run("live/publish.py", "--once", limit=300)
        if time.monotonic() - saved > SAVE_MIN * 60 and run("live/state.py", "save", limit=300):
            saved, dirty = time.monotonic(), False
        left = (end - datetime.now(IST)).total_seconds()
        time.sleep(max(0, min(EVERY_MIN * 60 - (time.monotonic() - began), left)))
    if server:
        server.terminate()
    if dirty:
        run("live/state.py", "save", limit=300)
    print(following)


def _check():
    at = lambda h, m=0: datetime(2026, 12, 3, h, m, tzinfo=IST)  # noqa: E731
    assert end_of(at(10)) == (at(15), "live.yml")
    assert end_of(at(23)) == (at(3) + timedelta(days=1), "relearn.yml")       # 5 h would pass 03:00
    assert end_of(at(22)) == (at(3) + timedelta(days=1), "relearn.yml")       # exactly 03:00
    assert end_of(at(3)) == (at(8), "live.yml")                               # relearn just ran: not again
    assert end_of(at(5, 30)) == (at(10, 30), "live.yml")
    print("ok")


if __name__ == "__main__":
    _check() if "--check" in sys.argv else main()
