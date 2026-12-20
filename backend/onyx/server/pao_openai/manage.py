"""PaoTeacherAgent: API keys and the token budget, for a server with no website.

docker compose exec api_server python -m onyx.server.pao_openai.manage <command>
"""

import argparse

from sqlalchemy.orm import Session

from onyx.db.api_key import fetch_api_keys, insert_api_key, remove_api_key
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.token_limit import (
    delete_token_rate_limit,
    fetch_all_global_token_rate_limits,
    insert_global_token_rate_limit,
)
from onyx.server.api_key.models import APIKeyArgs
from onyx.server.token_rate_limits.models import TokenRateLimitArgs


def create_key(db_session: Session, args: argparse.Namespace) -> None:
    if any(k.api_key_name == args.name for k in fetch_api_keys(db_session)):
        raise SystemExit(f"A key named '{args.name}' exists. Revoke it first.")
    key = insert_api_key(db_session, APIKeyArgs(name=args.name), None)
    print(f"{key.api_key}\nThis is shown once. Give it to IT over a private channel.")


def list_keys(db_session: Session, _: argparse.Namespace) -> None:
    for key in fetch_api_keys(db_session):
        print(key.api_key_id, key.api_key_name, key.api_key_display, sep="\t")


def revoke_key(db_session: Session, args: argparse.Namespace) -> None:
    remove_api_key(db_session, args.id)
    print(f"Revoked key {args.id}.")


def set_limit(db_session: Session, args: argparse.Namespace) -> None:
    """One budget for the whole server, replacing any earlier one."""
    new = TokenRateLimitArgs(
        enabled=True,
        token_budget=args.thousand_tokens,
        period_hours=args.days * 24,
    )
    old = [limit.id for limit in fetch_all_global_token_rate_limits(db_session)]
    insert_global_token_rate_limit(db_session, new)
    for limit_id in old:
        delete_token_rate_limit(db_session, limit_id)
    print(
        f"Limit set: {args.thousand_tokens},000 tokens per {args.days} day(s). "
        "A first limit takes effect within a minute."
    )


def show_limit(db_session: Session, _: argparse.Namespace) -> None:
    limits = fetch_all_global_token_rate_limits(db_session)
    if not limits:
        print("No limit.")
    for limit in limits:
        print(f"{limit.token_budget},000 tokens per {limit.period_hours // 24} day(s)")


def parser() -> argparse.ArgumentParser:
    main_parser = argparse.ArgumentParser(prog="manage", description=__doc__)
    commands = main_parser.add_subparsers(required=True)

    command = commands.add_parser("create-key", help="make an API key")
    command.add_argument("name")
    command.set_defaults(run=create_key)

    commands.add_parser("list-keys").set_defaults(run=list_keys)

    command = commands.add_parser("revoke-key")
    command.add_argument("id", type=int, help="from list-keys")
    command.set_defaults(run=revoke_key)

    command = commands.add_parser("set-limit", help="cap the tokens the server uses")
    command.add_argument("thousand_tokens", type=int)
    command.add_argument("--days", type=int, default=1)
    command.set_defaults(run=set_limit)

    commands.add_parser("show-limit").set_defaults(run=show_limit)
    return main_parser


def main() -> None:
    args = parser().parse_args()
    SqlEngine.init_engine(pool_size=1, max_overflow=1)
    with get_session_with_current_tenant() as db_session:
        args.run(db_session, args)


if __name__ == "__main__":
    main()
