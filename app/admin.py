"""Provision local users and tenant memberships from a trusted console."""

import argparse
import getpass

from sqlalchemy import select

from app.db.models import Tenant, TenantMembership, UserAccount
from app.db.session import session_scope
from app.security.accounts import hash_password


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    user_parser = commands.add_parser("create-user")
    user_parser.add_argument("username")
    tenant_parser = commands.add_parser("create-tenant")
    tenant_parser.add_argument("name")
    tenant_parser.add_argument("--owner", required=True, help="existing user to grant access")
    grant_parser = commands.add_parser("grant")
    grant_parser.add_argument("username")
    grant_parser.add_argument("tenant_name")
    args = parser.parse_args()

    password_hash = None
    if args.command == "create-user":
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Confirm password: "):
            parser.error("passwords do not match")
        try:
            password_hash = hash_password(password)
        except ValueError as exc:
            parser.error(str(exc))

    with session_scope() as db:
        if args.command == "create-user":
            if db.scalar(select(UserAccount).where(UserAccount.username == args.username)):
                parser.error("user already exists")
            db.add(UserAccount(username=args.username, password_hash=password_hash))
            print("User created")
        elif args.command == "create-tenant":
            user = db.scalar(select(UserAccount).where(UserAccount.username == args.owner))
            if user is None or user.is_demo:
                parser.error("owner must be an existing non-demo user")
            tenant = Tenant(name=args.name)
            db.add(tenant)
            db.flush()
            db.add(TenantMembership(user_id=user.id, tenant_id=tenant.id))
            print(f"Tenant created and access granted: {tenant.name}")
        elif args.command == "grant":
            user = db.scalar(select(UserAccount).where(UserAccount.username == args.username))
            tenant = db.scalar(select(Tenant).where(Tenant.name == args.tenant_name))
            if user is None or tenant is None:
                parser.error("user or tenant does not exist")
            if user.is_demo and not tenant.is_demo:
                parser.error("demo accounts cannot access live tenants")
            if db.get(TenantMembership, (user.id, tenant.id)) is None:
                db.add(TenantMembership(user_id=user.id, tenant_id=tenant.id))
            print("Membership granted")


if __name__ == "__main__":
    main()
