"""Local-only CLI for migrations, demo seed/reset, and OpenAPI snapshot export."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from dataguard.core.settings import load_settings
from dataguard.db.connection import get_connection
from dataguard.db.migrations import apply_migrations
from dataguard.db.seed import seed_demo_database
from dataguard.db.seed_figma import seed_figma_demo_database


def _cmd_migrate(db_path: Path) -> None:
    conn = get_connection(db_path)
    try:
        applied = apply_migrations(conn)
        print(json.dumps({"db_path": str(db_path), "applied": applied}, indent=2))
    finally:
        conn.close()


def _cmd_seed(
    db_path: Path,
    datasets_dir: Path,
    *,
    reset: bool,
    repo_root: Path,
    profile: str = "figma",
) -> None:
    if profile == "legacy":
        result = seed_demo_database(
            db_path,
            datasets_dir,
            reset=reset,
            allowed_reset_root=repo_root / "var",
        )
    else:
        result = seed_figma_demo_database(
            db_path,
            reset=reset,
            allowed_reset_root=repo_root / "var",
        )
    print(json.dumps(result, indent=2))


def _cmd_export_openapi(output_path: Path) -> None:
    from dataguard.api.app import create_app

    app = create_app()
    spec = app.openapi()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "exported": str(output_path.resolve()),
                "paths": sorted(spec.get("paths", {}).keys()),
            },
            indent=2,
        )
    )


def main(argv: list[str] | None = None) -> None:
    settings = load_settings()
    parser = argparse.ArgumentParser(
        prog="dataguard",
        description="DataGuard local-only administration CLI (never expose reset via HTTP).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="Apply pending domain and workflow SQLite migrations.")
    seed_parser = sub.add_parser(
        "seed", help="Seed local demo SQLite database if not yet initialized."
    )
    seed_parser.add_argument(
        "--profile",
        choices=("figma", "legacy"),
        default="figma",
        help="Seed profile: 'figma' (PDF §5 default) or 'legacy' (coffee_001).",
    )

    reset_parser = sub.add_parser(
        "reset",
        help="Reset and re-seed local demo SQLite database (restricted to var/).",
    )
    reset_parser.add_argument(
        "--yes",
        action="store_true",
        required=True,
        help="Explicit confirmation required to wipe and re-seed local demo DB.",
    )
    reset_parser.add_argument(
        "--profile",
        choices=("figma", "legacy"),
        default="figma",
        help="Seed profile: 'figma' (PDF §5 default) or 'legacy' (coffee_001).",
    )

    openapi_parser = sub.add_parser(
        "export-openapi",
        help="Export FastAPI OpenAPI JSON snapshot to docs/openapi.json.",
    )
    openapi_parser.add_argument(
        "--output",
        type=Path,
        default=settings.repo_root / "docs" / "openapi.json",
        help="Destination path for OpenAPI JSON snapshot.",
    )

    mcp_parser = sub.add_parser(
        "mcp",
        help="Run DataGuard read-only MCP server over stdio.",
    )
    mcp_sub = mcp_parser.add_subparsers(dest="mcp_command", required=True)
    mcp_sub.add_parser("serve", help="Start read-only MCP server on stdio.")

    args = parser.parse_args(argv)
    if args.command == "migrate":
        _cmd_migrate(settings.resolved_db_path)
    elif args.command == "seed":
        _cmd_seed(
            settings.resolved_db_path,
            settings.resolved_datasets_dir,
            reset=False,
            repo_root=settings.repo_root,
            profile=args.profile,
        )
    elif args.command == "reset":
        _cmd_seed(
            settings.resolved_db_path,
            settings.resolved_datasets_dir,
            reset=True,
            repo_root=settings.repo_root,
            profile=args.profile,
        )
    elif args.command == "export-openapi":
        _cmd_export_openapi(args.output)
    elif args.command == "mcp" and args.mcp_command == "serve":
        from dataguard.mcp.server import create_mcp_server

        server = create_mcp_server()
        server.run(transport="stdio")


if __name__ == "__main__":
    main()
