"""The site's working state (run database, trained model, latest reports) kept on the `state` branch, so scheduled
GitHub jobs can run Track Pulse with no laptop on: load it, do one live pass or the nightly relearn, save it back.

The repository is public and the model is private, so the branch only ever holds one encrypted bundle
(AES-256, key from the STATE_KEY environment variable: a GitHub Actions secret in the jobs, data/state.key on the
team's machine). Without the key the bundle is unreadable. Gzipped, the bundle stays under GitHub's 100 MB file
limit. The branch is a single commit, force-pushed each time, so it never grows a history.

    python live/state.py load    # state branch -> data/
    python live/state.py save    # data/ -> state branch (force-push)
"""
import io
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent
DATA = ROOT / "data"
BRANCH = "state"
WHATIF = ROOT / "public" / "whatif"  # the model's what-if answers, re-worked nightly
BUNDLE = "state.tar.gz.enc"
KEEP = ["model.joblib", "accuracy.json", "models.json"]  # besides the database


def key_env() -> dict:
    key = os.environ.get("STATE_KEY") or ((DATA / "state.key").read_text().strip() if (DATA / "state.key").exists() else "")
    if not key:
        sys.exit("STATE_KEY is not set (GitHub: repository secret; locally: data/state.key)")
    return {**os.environ, "STATE_KEY": key}


def openssl(*args: str, data: bytes) -> bytes:
    return subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-pass", "env:STATE_KEY",
                           *args], input=data, env=key_env(), check=True, capture_output=True).stdout


def git(*args, env=None) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, env=env, check=True, capture_output=True).stdout.decode().strip()


def load():
    git("fetch", "-q", "--depth=1", "origin", BRANCH)
    blob = subprocess.run(["git", "show", f"FETCH_HEAD:{BUNDLE}"], cwd=ROOT, check=True, capture_output=True).stdout
    DATA.mkdir(exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(openssl("-d", data=blob)), mode="r:gz") as tar:
        tar.extractall(DATA, filter="data")
    if (DATA / "whatif").exists():
        shutil.copytree(DATA / "whatif", WHATIF, dirs_exist_ok=True)
        shutil.rmtree(DATA / "whatif")
    print("loaded state:", sorted(p.name for p in DATA.iterdir() if p.name != "state.key"))


def save():
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tar:
        snap = Path(tmp) / "trackpulse.db"
        src, dst = sqlite3.connect(DATA / "trackpulse.db"), sqlite3.connect(snap)
        src.backup(dst)  # a consistent copy, WAL included
        src.close(), dst.close()  # `with` would only commit, and Windows can't delete an open file
        tar.add(snap, "trackpulse.db")
        for name in KEEP:
            if (DATA / name).exists():
                tar.add(DATA / name, name)
        if WHATIF.exists():
            tar.add(WHATIF, "whatif")
    sealed = openssl(data=buf.getvalue())
    env = {**os.environ, "GIT_INDEX_FILE": str(ROOT / ".git" / "state-index")}  # own index: main is untouched
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=ROOT, input=sealed, check=True,
                          capture_output=True).stdout.decode().strip()
    git("read-tree", "--empty", env=env)
    git("update-index", "--add", "--cacheinfo", f"100644,{blob},{BUNDLE}", env=env)
    # Vercel builds every branch it sees; this one holds only the encrypted bundle, so tell it not to try.
    skip = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=ROOT, check=True, capture_output=True,
                          input=b'{"git": {"deploymentEnabled": false}}').stdout.decode().strip()
    git("update-index", "--add", "--cacheinfo", f"100644,{skip},vercel.json", env=env)
    tree = git("write-tree", env=env)
    commit = git("commit-tree", tree, "-m", f"State {datetime.now():%d %b %H:%M} (encrypted)", env=env)
    git("push", "-q", "-f", "origin", f"{commit}:refs/heads/{BRANCH}")
    print("saved state", commit[:7], len(sealed) // 2**20, "MB encrypted")


if __name__ == "__main__":
    {"load": load, "save": save}[sys.argv[1]]()
