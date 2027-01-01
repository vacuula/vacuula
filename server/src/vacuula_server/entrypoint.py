"""Container entrypoint: drop privileges, migrate the DB, run the server.

Replaces the old ``sh -c "alembic upgrade head && exec vacuula-server"`` so
the image needs no shell in the startup path and the server runs as an
unprivileged user instead of root.

Behaviour:
- Started as root (the default, incl. the Home Assistant add-on): take
  ownership of the data directory for the runtime uid/gid, then drop to
  that uid/gid before doing anything else. This keeps existing root-owned
  data volumes working across the upgrade to a non-root server.
- Started as a non-root user (e.g. compose ``user: "10001:10001"``):
  skip the chown/drop and run directly. The data directory must already
  be writable by that user.
- Binding the privileged Gen3 port (335) as non-root works because the
  image sets ``cap_net_bind_service`` on the Python binary (and on hosts
  where ``net.ipv4.ip_unprivileged_port_start`` is 0, e.g. rootless
  Docker, no capability is needed at all).

PUID/PGID environment variables override the runtime uid/gid (default
10001). Set PUID=0 to keep running as root (not recommended).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

DEFAULT_UID = 10001
DEFAULT_GID = 10001


def _data_dir() -> Path:
    # Mirrors constants.BASE_DIR/DATA_DIR without importing the package:
    # vacuula_server/__init__ sets up file logging under the data dir at
    # import time, which must not happen before ownership is fixed.
    if sys.prefix != sys.base_prefix:
        return Path(sys.prefix).parent / "data"
    return Path.cwd() / "data"


def _chown_tree(root: Path, uid: int, gid: int) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [".", *dirnames, *filenames]:
            path = os.path.join(dirpath, name)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if st.st_uid != uid or st.st_gid != gid:
                os.lchown(path, uid, gid)


def drop_privileges() -> None:
    """If running as root, chown the data dir and drop to PUID/PGID."""
    if os.geteuid() != 0:
        return
    uid = int(os.environ.get("PUID", DEFAULT_UID))
    gid = int(os.environ.get("PGID", DEFAULT_GID))
    if uid == 0:
        return
    data_dir = _data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    _chown_tree(data_dir, uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    os.umask(0o027)


def main() -> None:
    drop_privileges()

    # Imported after the privilege drop: importing vacuula_server sets up
    # file logging under the data directory.
    from alembic import command
    from alembic.config import Config

    from vacuula_server import main as server_main
    from vacuula_server.constants import ALEMBIC_INI

    command.upgrade(Config(ALEMBIC_INI), "head")
    server_main()


if __name__ == "__main__":
    main()
