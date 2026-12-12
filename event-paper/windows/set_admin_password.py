"""Set the restored local admin password from the server console."""
import argparse
from getpass import getpass
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from ledger import password_hash


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    args = parser.parse_args()
    filename = args.ledger.resolve(strict=True)
    password = getpass("New Arc admin password (12-128 characters): ")
    if not 12 <= len(password) <= 128 or password != getpass("Confirm new password: "):
        parser.exit(1, "Password length or confirmation did not match.\n")
    salt = os.urandom(32)
    digest = password_hash(password, salt)
    del password
    with sqlite3.connect(filename.as_uri() + "?mode=rw", uri=True, timeout=5) as db:
        if db.execute("UPDATE account SET salt=?, password_hash=? WHERE id=1", (salt, digest)).rowcount != 1:
            raise RuntimeError("Restored admin account missing")
        db.execute("DELETE FROM session")
    print("Local admin password updated.")


if __name__ == "__main__":
    main()
