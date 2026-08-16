#!/usr/bin/env python3
"""Safe one-shot CLI for Operations Master and Network 21 Sheets.

Examples:
  python3 network21_sync.py --ensure
  python3 network21_sync.py --sync
  python3 network21_sync.py --sync --dry-run
  python3 network21_sync.py --share --partner-email partner@example.com

Creation and ordinary sync are private. Sharing requires a named user and
never creates an anyone-with-link permission.
"""
import argparse
import json
import sys

import google_api
import network21_sheet


def _issues(result):
    imported = result.get("import") or {}
    labels = result.get("labels") or {}
    exported = result.get("export") or {}
    return (len(imported.get("unknown_rows") or [])
            + len(imported.get("duplicate_parcels") or [])
            + len(imported.get("invalid") or [])
            + len(imported.get("conflicts") or [])
            + len(labels.get("failures") or [])
            + len(exported.get("duplicate_parcels") or [])
            + len(exported.get("skipped") or [])
            + len(exported.get("raced") or [])
            + len(result.get("warnings") or []))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--ensure", action="store_true",
                        help="privately create/repair both new workbooks")
    action.add_argument("--sync", action="store_true",
                        help="import partner edits, upload labels, then export")
    action.add_argument("--share", action="store_true",
                        help="share with one named partner; never public")
    parser.add_argument("--partner-email",
                        help="named Google user for --share")
    parser.add_argument("--dry-run", action="store_true",
                        help="read/validate without DB, Drive or Sheet writes")
    parser.add_argument("--db", default=network21_sheet.DB,
                        help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.dry_run and not args.sync:
        parser.error("--dry-run is only valid with --sync")
    if args.partner_email and not args.share:
        parser.error("--partner-email is only valid with --share")
    if args.share and not args.partner_email:
        parser.error("--share requires --partner-email")
    access = google_api.access_token()
    if not access:
        print(google_api.RECONNECT_HINT, file=sys.stderr)
        return 1
    try:
        with network21_sheet.sync_lock():
            if args.ensure:
                network = network21_sheet.ensure_network_resources(access)
                operations = network21_sheet.sync_operations_master(access, args.db)
                result = {
                    "ok": True, "private": True,
                    "dispatch_url": network21_sheet.dispatch_url(),
                    "operations_url": network21_sheet.operations_url(),
                    "network": network, "operations": operations,
                }
            elif args.share:
                shared = network21_sheet.share_network_resources(
                    access, args.partner_email)
                result = {"ok": True, "shared": True,
                          "dispatch_url": network21_sheet.dispatch_url(),
                          "protection": shared.get("protection")}
            else:
                result = network21_sheet.sync_network21(
                    access, args.db, dry_run=args.dry_run)
                if not args.dry_run:
                    result["operations"] = network21_sheet.sync_operations_master(
                        access, args.db)
                issue_count = _issues(result)
                result["ok"] = issue_count == 0
                if not args.dry_run:
                    network21_sheet.record_health(
                        not issue_count,
                        ("sync completed" if not issue_count else
                         f"sync completed with {issue_count} item(s) needing review"),
                        imported=(result.get("import") or {}).get("updated", 0),
                        exported=(result.get("export") or {}).get("exported", 0),
                        labels=(result.get("labels") or {}).get("uploaded", 0),
                        issues=issue_count)
                print(json.dumps(result, indent=2, sort_keys=True))
                return 0 if (args.dry_run or not issue_count) else 2
    except Exception as exc:
        if not args.dry_run:
            network21_sheet.record_health(False, str(exc))
        print(json.dumps({"ok": False, "error": str(exc)[:300]}), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
