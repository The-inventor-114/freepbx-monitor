"""Conservative snapshots: interleaved changes invalidate and schedule a resync."""

import time
from dataclasses import dataclass
from threading import Event

from pydantic import ValidationError

from collector.ami import AMIError
from collector.snapshot import Normalized, SnapshotError, normalize

ACTIONS = (
    "PJSIPShowEndpoints", "PJSIPShowContacts", "PJSIPShowRegistrationsOutbound",
    "CoreShowChannels", "ExtensionStateList", "IAXpeers", "IAXregistry",
    "QueueStatus", "QueueSummary",
)


@dataclass
class Observation:
    status: str
    snapshot: Normalized | None = None
    observed_at: float | None = None
    inventory_observed_at: float | None = None
    reason: str | None = None


def capture(client, inventory):
    client.drain_events()
    observed_at = time.time()
    deadline = time.monotonic() + 10
    lists = {action: client.request(action, deadline=deadline) for action in ACTIONS}
    result = normalize(inventory, lists)
    # No transaction spans these AMI lists. Do not label a mixed-time snapshot fresh.
    if client.drain_events():
        return Observation("incomplete")
    return Observation("fresh", result, observed_at)


def observe(connect, load_inventory, *, stop=None, resync_seconds=15, retry_seconds=1):
    """No network transmission or logging; consumers receive projected observations."""
    stop = stop or Event()
    backoff = retry_seconds
    while not stop.is_set():
        client = None
        try:
            client = connect()
            while not stop.is_set():
                try:
                    inventory = load_inventory()
                except (SnapshotError, OSError, ValidationError):
                    yield Observation("incomplete", reason="inventory_unavailable")
                    break
                observation = capture(client, inventory)
                observation.inventory_observed_at = getattr(load_inventory, "observed_at", None)
                yield observation
                if observation.status == "fresh":
                    backoff = retry_seconds
                # Coalesce events and bound full-list requests even on a busy PBX.
                if stop.wait(1):
                    break
                resync_at = time.monotonic() + resync_seconds
                while observation.status == "fresh" and not stop.is_set():
                    events = client.listen(min(1, max(.01, resync_at - time.monotonic())))
                    if events:
                        yield Observation("incomplete", inventory_observed_at=getattr(
                            load_inventory, "observed_at", None))
                        break
                    if time.monotonic() >= resync_at:
                        client.request("Ping")
                        break
        except (AMIError, SnapshotError, OSError, ValidationError):
            yield Observation("offline", inventory_observed_at=getattr(
                load_inventory, "observed_at", None))
        finally:
            if client is not None:
                client.close()
        if stop.wait(backoff):
            break
        backoff = min(30, backoff * 2)
