"""EVAQ administration from the command line.

  python -m evaq.auth.cli create-user --username jdoe --name "J Doe" --role engineer [--admin]
  python -m evaq.auth.cli list-users
  python -m evaq.auth.cli set-role --username jdoe --role checker
  python -m evaq.auth.cli disable --username jdoe
  python -m evaq.auth.cli migrate [--dry-run]

The password for create-user is typed at a prompt (or read from EVAQ_NEW_PASSWORD
for scripted set-ups); it is never a command-line argument, so it stays out of the
shell history.  The database is EVAQ_DATABASE_URL, or evaq.db in EVAQ_DATA_DIR.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from ..db import get_engine
from .rbac import ROLES
from .service import AuthError, AuthService


def _data_dir() -> Path:
    return Path(os.environ.get("EVAQ_DATA_DIR", Path(__file__).resolve().parents[2] / "data"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="evaq-admin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    cu = sub.add_parser("create-user")
    cu.add_argument("--username", required=True)
    cu.add_argument("--name", required=True)
    cu.add_argument("--email", default="")
    cu.add_argument("--role", choices=ROLES, required=True)
    cu.add_argument("--admin", action="store_true")
    sub.add_parser("list-users")
    sr = sub.add_parser("set-role")
    sr.add_argument("--username", required=True)
    sr.add_argument("--role", choices=ROLES, required=True)
    ds = sub.add_parser("disable")
    ds.add_argument("--username", required=True)
    mg = sub.add_parser("migrate")
    mg.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    eng = get_engine(data_dir=_data_dir())
    svc = AuthService(eng)
    cli_user = dict(id=None, username="cli")
    try:
        if a.cmd == "create-user":
            pw = os.environ.get("EVAQ_NEW_PASSWORD") or getpass.getpass("Password: ")
            if not os.environ.get("EVAQ_NEW_PASSWORD") and getpass.getpass("Again: ") != pw:
                print("Passwords differ", file=sys.stderr)
                return 2
            u = svc.create_user(a.username, a.name, a.role, password=pw, email=a.email, is_admin=a.admin, by=cli_user)
            print(json.dumps(u, indent=1))
        elif a.cmd == "list-users":
            for u in svc.list_users():
                print(f"{u['username']:24} {u['role']:9} {'admin' if u['is_admin'] else '':5} "
                      f"{'active' if u['active'] else 'disabled'}  {u['name']}")
        elif a.cmd in ("set-role", "disable"):
            u = next((x for x in svc.list_users() if x["username"] == a.username.lower()), None)
            if u is None:
                print("No such user", file=sys.stderr)
                return 1
            ch = dict(role=a.role) if a.cmd == "set-role" else dict(active=False)
            print(json.dumps(svc.update_user(u["id"], by=cli_user, **ch), indent=1))
        elif a.cmd == "migrate":
            from .migrate import migrate_file_projects
            print(json.dumps(migrate_file_projects(_data_dir(), eng, dry_run=a.dry_run), indent=1))
    except (AuthError, ValueError) as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
