"""One-command synthetic demo launcher: seeds isolated DB, prints token, starts server."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from qareen_core.config import token  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=2846)
    args = parser.parse_args()

    temp = Path(tempfile.mkdtemp(prefix="qareen-demo-"))
    os.chmod(temp, 0o700)
    data_dir = temp / "private"
    db_path = temp / "events.db"
    env = dict(os.environ)
    env["QAREEN_DATA_DIR"] = str(data_dir)
    env["QAREEN_DB_PATH"] = str(db_path)

    os.environ["QAREEN_DATA_DIR"] = str(data_dir)
    admin_token = token("admin")

    try:
        subprocess.run(
            [sys.executable, str(ROOT / "scripts/demo.py"), "--db", str(db_path)],
            env=env,
            check=True,
        )
        print()
        print("=" * 64)
        print("  Qareen Synthetic Demo")
        print(f"  Dashboard:   http://127.0.0.1:{args.port}/")
        print(f"  Admin token: {admin_token}")
        print("  Try searching 'SQLite' or 'yesterday', then review Proposals.")
        print("  Press Ctrl+C to stop and clean up temporary demo data.")
        print("=" * 64)
        print(flush=True)
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "embedding_server.py"),
                "--demo",
                "--host",
                args.host,
                "--port",
                str(args.port),
            ],
            env=env,
            check=False,
        )
    except KeyboardInterrupt:
        pass
    finally:
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    main()
