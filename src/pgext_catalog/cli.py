"""Admin CLI:  pgext-catalog {seed,create-key,revoke-key,list-keys,openapi}"""

import argparse
import sys

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .auth import generate_key
from .db import get_engine
from .models import ApiKey, Extension, ExtensionVersion, Package, VersionPgSupport
from .seed_data import SEEDS, packages_for


def seed(session: Session, *, if_empty: bool = False, replace: bool = False) -> int:
    """Load SEEDS. `replace` swaps the whole catalogue in one transaction, so readers see
    either the old catalogue or the new one, never a half-empty one. API keys are untouched."""
    if if_empty and session.scalar(select(func.count()).select_from(Extension)):
        return 0
    if replace:
        session.execute(delete(Extension))  # versions, PG support, packages: ON DELETE CASCADE
    for s in SEEDS:
        ext = Extension(
            name=s.name,
            summary=s.summary,
            description=s.description,
            category=s.category,
            license=s.license,
            homepage=s.homepage,
            repository=s.repository,
            source=s.source,
        )
        session.add(ext)
        session.flush()
        pkgs = packages_for(s)
        # Insert oldest first so publication order (id) matches release order.
        for i, (version, pgs) in enumerate(reversed(s.versions)):
            v = ExtensionVersion(
                extension_id=ext.id, version=version, is_latest=(i == len(s.versions) - 1)
            )
            session.add(v)
            session.flush()
            session.add_all(VersionPgSupport(version_id=v.id, pg_major=pg) for pg in pgs)
            session.flush()
            session.add_all(
                Package(version_id=v.id, pg_major=pg, format=fmt, repository=repo, package_name=n)
                for pg, fmt, repo, n in pkgs[version]
            )
    session.commit()
    return len(SEEDS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pgext-catalog")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_seed = sub.add_parser("seed", help="load the curated extension catalogue")
    mode = p_seed.add_mutually_exclusive_group()
    mode.add_argument("--if-empty", action="store_true", help="no-op if data exists")
    mode.add_argument(
        "--replace", action="store_true", help="delete the catalogue and reload it (keeps keys)"
    )
    p_key = sub.add_parser("create-key", help="create an API key (printed once)")
    p_key.add_argument("name", help="who/what the key is for")
    p_rev = sub.add_parser("revoke-key", help="revoke an API key by prefix")
    p_rev.add_argument("prefix")
    sub.add_parser("list-keys")
    sub.add_parser("openapi", help="print the OpenAPI document (the committed openapi.json)")
    args = parser.parse_args(argv)

    if args.cmd == "openapi":  # needs no database
        from .main import create_app
        from .openapi import render

        sys.stdout.write(render(create_app()))
        return 0

    with Session(get_engine()) as session:
        if args.cmd == "seed":
            n = seed(session, if_empty=args.if_empty, replace=args.replace)
            print(f"seeded {n} extensions" if n else "catalogue not empty; skipped seeding")
        elif args.cmd == "create-key":
            full, prefix, digest = generate_key()
            session.add(ApiKey(name=args.name, key_prefix=prefix, key_hash=digest))
            session.commit()
            print(full)
            print(f"(prefix {prefix}; store it now, it cannot be shown again)", file=sys.stderr)
        elif args.cmd == "revoke-key":
            res = session.execute(
                update(ApiKey)
                .where(ApiKey.key_prefix == args.prefix, ApiKey.revoked_at.is_(None))
                .values(revoked_at=func.now())
            )
            session.commit()
            if not res.rowcount:
                print("no active key with that prefix", file=sys.stderr)
                return 1
            print(f"revoked {args.prefix}")
        elif args.cmd == "list-keys":
            for k in session.scalars(select(ApiKey).order_by(ApiKey.id)):
                state = f"revoked {k.revoked_at:%F}" if k.revoked_at else "active"
                print(f"{k.key_prefix}  {k.name:<30} {state}  last used: {k.last_used_at or '-'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
