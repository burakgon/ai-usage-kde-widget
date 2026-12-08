from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from . import __version__
from .core import share
from .core.catalog import PROVIDER_IDS
from .core.snapshot import (
    LOGIN_TAG_PROVIDERS,
    RESET_DETAIL_PROVIDERS,
    catalog_snapshot,
    collect_snapshot,
)
from .core.update import check_for_update


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="ai-usage-kde",
        description="Read local AI CLI sessions and print subscription usage as JSON.",
    )
    result.add_argument("--json", action="store_true", help="Print JSON (the default).")
    result.add_argument(
        "--providers",
        metavar="IDS",
        help="Comma-separated tracked provider IDs.",
    )
    result.add_argument(
        "--reset-details",
        metavar="IDS",
        help=(
            "Comma-separated providers whose banked-reset details may be read "
            "this time (claude, codex). The widget asks at most hourly."
        ),
    )
    result.add_argument(
        "--login-tags",
        metavar="IDS",
        help=(
            "Comma-separated providers (claude) whose stored-login tag to "
            "report, so the widget can end a rate-limit wait after a new "
            "sign-in. Reads file metadata only; no request is made for them."
        ),
    )
    result.add_argument(
        "--catalog",
        action="store_true",
        help="Print the provider catalog without reading credentials or using the network.",
    )
    result.add_argument(
        "--check-update",
        action="store_true",
        help="Check the latest GitHub release without reading provider credentials.",
    )
    sharing = result.add_argument_group(
        "sharing",
        "Save what the widget shows for other apps, in AI Usage's shared format, "
        "to ~/.local/state/ai-usage/usage.json. The file never holds a credential.",
    )
    sharing.add_argument(
        "--share",
        action="store_true",
        help="Also save this refresh's reading. A failed save never changes the JSON printed.",
    )
    sharing.add_argument(
        "--share-only",
        action="store_true",
        help=(
            "Save the last reading again under the --share-* settings, without "
            "reading a login or using the network."
        ),
    )
    sharing.add_argument(
        "--share-remove",
        action="store_true",
        help="Delete the shared reading.",
    )
    sharing.add_argument(
        "--share-order",
        metavar="IDS",
        help="Comma-separated tracked provider IDs, in the widget's order.",
    )
    sharing.add_argument(
        "--share-panel",
        metavar="SPEC",
        help="Each provider's panel metrics, as claude:weekly+fable,codex:weekly.",
    )
    sharing.add_argument(
        "--share-mode",
        metavar="MODE",
        help="The number the widget shows: left (or remaining) or used.",
    )
    sharing.add_argument(
        "--share-interval",
        metavar="SECONDS",
        type=int,
        help="How often the widget refreshes.",
    )
    result.add_argument("--version", action="version", version=__version__)
    return result


def _share_settings(args: argparse.Namespace) -> share.ShareSettings:
    order = args.share_order if args.share_order is not None else args.providers
    return share.ShareSettings.from_arguments(
        order,
        args.share_panel,
        args.share_mode,
        args.share_interval,
    )


def _provider_ids(
    value: str | None,
    argument_parser: argparse.ArgumentParser,
    supported=PROVIDER_IDS,
):
    if value is None:
        return None
    ids = [item.strip() for item in value.split(",") if item.strip()]
    invalid = [item for item in ids if item not in supported]
    if invalid:
        argument_parser.error(f"unsupported provider(s): {', '.join(invalid)}")
    return list(dict.fromkeys(ids))


def main(argv: Sequence[str] | None = None) -> int:
    argument_parser = parser()
    args = argument_parser.parse_args(argv)
    if args.share_remove:
        share.remove()
        return 0
    if args.share_only:
        try:
            share.resave(_share_settings(args))
        except OSError as error:
            print(f"Couldn't save the shared reading: {error}", file=sys.stderr)
            return 1
        return 0
    if args.check_update:
        payload = {
            "schema_version": 2,
            "update": check_for_update(__version__),
        }
    elif args.catalog:
        payload = catalog_snapshot()
    else:
        payload = collect_snapshot(
            provider_ids=_provider_ids(args.providers, argument_parser),
            reset_details=_provider_ids(
                args.reset_details,
                argument_parser,
                RESET_DETAIL_PROVIDERS,
            ) or (),
            login_tag_providers=_provider_ids(
                args.login_tags,
                argument_parser,
                LOGIN_TAG_PROVIDERS,
            ) or (),
        )
        if args.share:
            try:
                share.save(payload, _share_settings(args))
            except Exception as error:  # noqa: BLE001 - the reading matters more
                # The widget still gets its reading; the file waits for the next one.
                print(f"Couldn't save the shared reading: {error}", file=sys.stderr)
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return 0


def print_json() -> int:
    """Console-script compatibility entry point."""
    return main()
