"""Collect one snapshot (one call per member): fetch -> append to the day file -> rebuild series.json -> git commit -> push.

    uv run collector/run.py                  # Chrome, then commit and push
    uv run collector/run.py --browser safari
    uv run collector/run.py --no-push        # commit only
    uv run collector/run.py --no-git         # write the files only
    uv run collector/run.py --dry-run        # fetch and print, write nothing
    uv run collector/run.py --rebuild-only   # rebuild docs/series.json from the raw log, no fetch
    uv run collector/run.py --test-webhook   # send one test message

A run that was stopped (HTTP 403/429 or a bad response) writes nothing.
"""
import argparse
import json
import sys

import snapshot
from const import ROOT, SERIES_FILE, SNAP_DIR, UNKNOWN_CLASS
from gitpush import commit_and_push
import notify
from notify import send
from schedule import next_run


def publish(message, args):
    """Commit and push. Return what happened ("pushed", "committed", "nothing to commit", "not committed")."""
    if args.no_git:
        return "not committed"
    try:
        out = commit_and_push(message, [SNAP_DIR, SERIES_FILE], push=not args.no_push)
    except RuntimeError as e:
        now = snapshot.now()
        send(notify.failure(now, "git failed", str(e), next_run(now), written=True))
        sys.exit(f"{e}\nThe files are saved. Fix git, then commit them by hand.")
    print(out)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--browser", choices=["chrome", "safari"], default="chrome")
    p.add_argument("--no-push", action="store_true", help="commit but do not push")
    p.add_argument("--no-git", action="store_true", help="write files but do not commit")
    p.add_argument("--dry-run", action="store_true", help="fetch and print, write nothing")
    p.add_argument("--rebuild-only", action="store_true", help="rebuild series.json, no fetch")
    p.add_argument("--test-webhook", action="store_true", help="send one test message to the webhook and exit")
    args = p.parse_args()

    if args.test_webhook:
        now = snapshot.now()
        ok = send(notify.summary(now, 30, [], 12, 0, 0, "pushed", next_run(now)))
        ok = send(notify.failure(now, "TEST (not a real failure)", "This is only a test of the alert ping.", next_run(now))) and ok
        sys.exit(0 if ok else "webhook is off (no URL) or the post failed")

    if args.rebuild_only:
        data = snapshot.write_series()
        print(f"rebuilt {SERIES_FILE.relative_to(ROOT)}: {data['snapshot_count']} snapshots, {len(data['members'])} members")
        publish("rebuild series", args)
        return

    from fetcher import fetch_all  # imports selenium only when we really fetch

    taken_at = snapshot.now()
    try:
        result = fetch_all(args.browser)
    except Exception as e:                       # e.g. Chrome did not start
        if not args.dry_run:
            send(notify.failure(taken_at, "crashed", f"{type(e).__name__}: {e}", next_run(taken_at)))
        raise
    if result.stopped:
        print(f"STOP: {result.stopped}\nNothing was written.", file=sys.stderr)
        if not args.dry_run:
            send(notify.failure(taken_at, "stopped", result.stopped, next_run(taken_at)))
        sys.exit(1)

    records = [rec for rec in result.data.values() if rec]
    missing = [name for name, rec in result.data.items() if rec is None]
    snap = snapshot.build_snapshot(records, taken_at)
    print(f"{len(result.data)} members in {result.requests} calls: "
          f"{len(records)} found, {len(missing)} not found, {result.errors} errors"
          + (f", {result.retries} retries" if result.retries else ""))
    if missing:
        print("not found:", ", ".join(missing))
    unknown = {}
    for rec in records:
        if rec["class"].startswith(UNKNOWN_CLASS):
            unknown.setdefault(rec["class"], []).append(rec["char_name"])
    for cls, names in unknown.items():
        print(f"new class {cls} ({', '.join(names)}): add it to CLASS_HASH_TO_NAME in const.py")
    if args.dry_run:
        print(json.dumps(snap, ensure_ascii=False, indent=2))
        return

    path = snapshot.append_snapshot(snap)
    data = snapshot.write_series()
    print(f"appended to {path.relative_to(ROOT)} · series has {data['snapshot_count']} snapshots")
    published = publish(f"snapshot {snap['taken_at']}", args)
    send(notify.summary(taken_at, len(records), missing, result.requests, result.retries,
                        result.errors, published, next_run(snapshot.now()), unknown))


if __name__ == "__main__":
    main()
