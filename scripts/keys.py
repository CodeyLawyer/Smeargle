"""Manage Smeargle API keys: create | revoke | list.

The key file location comes from SMEARGLE_KEY_FILE (default: $SMEARGLE_DATA_DIR/keys.json,
same rule as smeargle.config). The plaintext key is printed once to stdout and never stored.
"""
from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence

from smeargle.auth import KeyStore, KeyStoreError
from smeargle.config import key_file_from_env


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="keys", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("create", help="create a key for a user").add_argument("user")
    sub.add_parser("revoke", help="revoke a user's key").add_argument("user")
    sub.add_parser("list", help="list users with an active key")
    args = parser.parse_args(argv)

    store = KeyStore(key_file_from_env(os.environ if env is None else env))
    try:
        if args.cmd == "create":
            key = store.create(args.user)
            print("Key shown only once - store it now, it cannot be recovered.", file=sys.stderr)
            print(key)
        elif args.cmd == "revoke":
            store.revoke(args.user)
            print(f"revoked {args.user}", file=sys.stderr)
        else:
            for user in store.list_users():
                print(user)
    except KeyError:
        print(f"error: user {args.user!r} has no active key", file=sys.stderr)
        return 1
    except (ValueError, KeyStoreError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: cannot access key file ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
