"""Provision provider-issued OAuth tokens without accepting secrets in command arguments."""
from argparse import ArgumentParser
from getpass import getpass
from os import environ
from uuid import UUID

from sqlalchemy import select

from app.database.research import research_engine
from app.database.workspace import workspaces
from app.services.publishing import store_connection


def main():
    parser = ArgumentParser()
    parser.add_argument("workspace_id", type=UUID)
    parser.add_argument("profile_id")
    parser.add_argument("provider_account")
    parser.add_argument("--scope", required=True)
    parser.add_argument("--expires-at", type=int, help="Provider expiry, Unix seconds")
    args = parser.parse_args()
    engine = research_engine(environ["APP_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            state = connection.scalar(select(workspaces.c.state).where(workspaces.c.user_id == args.workspace_id))
            account = next((account for account in (state or {}).get("accounts", [])
                            if account["id"] == args.profile_id), None)
            if account is None:
                parser.error("Workspace profile not found.")
        access = getpass("Provider OAuth access token: ").strip()
        refresh = getpass("Provider refresh token (optional): ").strip()
        if not access:
            parser.error("An OAuth access token is required.")
        token = {"access_token": access, "account": args.provider_account, "scope": args.scope}
        if refresh:
            token["refresh_token"] = refresh
        if args.expires_at:
            token["expires_at"] = args.expires_at
        with engine.begin() as connection:
            store_connection(connection, args.workspace_id, args.profile_id, account["platform"], token)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
