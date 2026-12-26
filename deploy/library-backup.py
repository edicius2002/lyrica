"""Pull a consistent Pi snapshot over trusted SSH into a seven-day local rotation."""

import argparse
import os
import re
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from datetime import date
from pathlib import Path

SNAPSHOT = """
import os, sqlite3
from pathlib import Path
os.umask(0o077)
os.chdir(Path.home() / ".local/share/lyrica-library")
Path("backups").mkdir(exist_ok=True)
source = sqlite3.connect("file:data/library.sqlite3?mode=ro", uri=True)
dest = sqlite3.connect("backups/desktop-next.sqlite3")
source.backup(dest)
if dest.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
    raise RuntimeError("Pi backup failed integrity check")
dest.close()
os.replace("backups/desktop-next.sqlite3", "backups/desktop.sqlite3")
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("alias")
    parser.add_argument("hostname")
    parser.add_argument("host_key_alias")
    parser.add_argument("destination", type=Path)
    parser.add_argument("library_id")
    args = parser.parse_args()
    for name in (args.alias, args.hostname, args.host_key_alias):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name):
            parser.error("Invalid SSH host")
    options = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ConnectTimeout=10", "-o", f"HostName={args.hostname}",
               "-o", f"HostKeyAlias={args.host_key_alias}"]
    tools = (Path(os.environ["SystemRoot"]) / "System32/OpenSSH" if os.name == "nt"
             else Path("/usr/bin"))
    # Only validated SSH names and a fixed remote command. No shell on the client.
    ssh = tools / ("ssh.exe" if os.name == "nt" else "ssh")
    subprocess.run([ssh, *options, args.alias, "python3 -"],  # noqa: S603
                   input=SNAPSHOT.encode(), check=True, timeout=300)
    args.destination.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=args.destination) as work:
        path = Path(work) / "snapshot.sqlite3"
        command = "cat ~/.local/share/lyrica-library/backups/desktop.sqlite3"
        with path.open("xb") as output:
            subprocess.run([ssh, *options, args.alias, command],  # noqa: S603
                           stdout=output, timeout=1800, check=True)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or db.execute("SELECT id FROM library_identity").fetchall()
                    != [(args.library_id,)]):
                raise RuntimeError("Invalid snapshot or different library")
        path.replace(args.destination / f"library-{date.today().weekday()}.sqlite3")


if __name__ == "__main__":
    main()
