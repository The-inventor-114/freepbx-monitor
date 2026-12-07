"""Read local AMI once and print only aggregate counters; no telemetry upload."""

import argparse
import configparser
import json
import os
import stat
import time
from pathlib import Path

from pydantic import ValidationError

from collector.ami import AMIClient, AMIError
from collector.inventory_source import InventorySource
from collector.monitor import ACTIONS, capture
from collector.snapshot import Inventory, SnapshotError


def load_credentials(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise SnapshotError("manager_config_not_regular")
        if os.name == "posix" and info.st_mode & 0o027:
            raise SnapshotError("manager_config_permissions")
        content = source.read(16385)
    if len(content) > 16384:
        raise SnapshotError("manager_config_size")
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(content.decode("utf-8"))
    secret = parser.get("pbx_monitor", "secret")
    if not secret:
        raise SnapshotError("manager_secret_missing")
    return "pbx_monitor", secret


def load_inventory(path):
    with Path(path).open("rb") as source:
        content = source.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise SnapshotError("inventory_size")
    try:
        return Inventory.model_validate_json(content)
    except ValidationError:
        raise SnapshotError("inventory_invalid") from None


def probe(client):
    deadline = time.monotonic() + 10
    client.drain_events()
    counts = {action: len(client.request(action, deadline=deadline)) for action in ACTIONS}
    events = len(client.drain_events())
    return {"status": "incomplete" if events else "snapshot_ok", "list_items": counts,
            "events_during_snapshot": events}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manager-config", default="/etc/asterisk/manager_pbx_monitor.conf")
    inventory_options = parser.add_mutually_exclusive_group()
    inventory_options.add_argument("--inventory", help="Private test inventory JSON")
    inventory_options.add_argument("--freepbx-inventory", action="store_true",
                                   help="Read a fresh local FreePBX metadata snapshot")
    args = parser.parse_args(argv)
    client = None
    try:
        source = InventorySource() if args.freepbx_inventory else None
        inventory = None
        if source is not None:
            inventory = source()
        elif args.inventory:
            inventory = load_inventory(args.inventory)
        username, secret = load_credentials(args.manager_config)
        client = AMIClient.connect(username, secret)
        if inventory is None:
            report = probe(client)
        else:
            observation = capture(client, inventory)
            report = {"status": observation.status}
            if observation.snapshot is not None:
                data = observation.snapshot.data
                report.update(extensions=len(data.extensions), trunks=len(data.trunks),
                              queues=len(data.queues), channels=data.channels,
                              unclassified=len(observation.snapshot.unclassified_endpoints))
        if source is not None:
            report.update(inventory_age_seconds=round(time.time() - source.observed_at, 1),
                          unmapped_devices=source.unmapped_devices)
        print(json.dumps(report), flush=True)
        return 0 if report["status"] in ("fresh", "snapshot_ok") else 2
    except (AMIError, SnapshotError) as error:
        print(json.dumps({"status": "error", "code": str(error)}), flush=True)
        return 1
    except (OSError, configparser.Error, UnicodeError, ValidationError):
        print(json.dumps({"status": "error", "code": "local_check_failed"}), flush=True)
        return 1
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
