"""Set up the demo: `python -m demo`

Builds repos/demo-orders-service (a Spring Boot + MongoDB service with 10 seeded bugs in its git history), writes
the production log of the first bug to logs/demo-orders-service.log, and seeds the demo database if DEMO_MONGO_URI
points at a reachable MongoDB."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from .scenarios import DEMO_SCENARIO, REPO_NAME, build
from .seed import seed


def main() -> int:
    repo_dir = Path("repos") / REPO_NAME
    shutil.rmtree(repo_dir, ignore_errors=True)  # rebuilt each time; the commits are deterministic
    demo = next(b for b in build(repo_dir) if b.scenario is DEMO_SCENARIO)
    log_file = Path("logs") / f"{REPO_NAME}.log"
    log_file.parent.mkdir(exist_ok=True)
    log_file.write_text(demo.log_text, encoding="utf-8")
    print(f"Repository: {repo_dir}  (the bug was introduced by commit {demo.bug_commit[:10]})")
    print(f"Log file:   {log_file}")

    db_flag = ""
    uri = os.environ.get("DEMO_MONGO_URI")
    if uri:
        from pymongo import MongoClient
        from pymongo.errors import PyMongoError
        try:
            with MongoClient(uri, serverSelectionTimeoutMS=3000) as client:
                print(f"Database:   seeded orders_service {seed(client['orders_service'])}")
        except PyMongoError as exc:
            print(f"Database:   not reachable ({type(exc).__name__}); analyze with --no-db")
            db_flag = " --no-db"
    else:
        print("Database:   DEMO_MONGO_URI not set; analyze with --no-db (or start MongoDB and set it)")
        db_flag = " --no-db"

    print("\nNext:\n  incidentpilot analyze --service demo-orders-service --log logs/demo-orders-service.log "
          f'--title "Checkout failing" --from {demo.window_from.isoformat()} --to {demo.window_to.isoformat()}{db_flag}')
    return 0


if __name__ == "__main__":
    sys.exit(main())
