"""Complete snapshots plus ordered AMI events, with bounded reconciliation."""

import time
from dataclasses import dataclass
from threading import Event

from pydantic import ValidationError

from collector.ami import AMIError
from collector.events import EventMirror, RestartRequired, ResyncRequired
from collector.snapshot import Normalized, SnapshotError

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


def _capture(client, inventory):
    pending = client.drain_ordered_events()
    if any(event.get("Event") == "Shutdown" for _, event in pending):
        raise RestartRequired("ami_restart")
    sequence = client.event_counter
    observed_at = time.time()
    deadline = time.monotonic() + 10
    lists = {action: client.request(action, deadline=deadline) for action in ACTIONS}
    try:
        mirror = EventMirror(inventory, lists, client.row_versions, client.request_starts,
                             sequence=sequence, ends=client.request_ends)
        mirror.apply(client.drain_ordered_events())
        return Observation("fresh", mirror.result(), observed_at), mirror
    except RestartRequired:
        raise
    except ResyncRequired as error:
        return Observation("incomplete", reason=str(error)), None


def capture(client, inventory):
    return _capture(client, inventory)[0]


def observe(connect, load_inventory, *, stop=None, resync_seconds=15, retry_seconds=1):
    """No network transmission or logging; consumers receive projected observations."""
    stop = stop or Event()
    backoff = retry_seconds
    last_capture = float("-inf")
    while not stop.is_set():
        client = None
        try:
            client = connect()
            while not stop.is_set():
                if stop.wait(max(0, 1 - (time.monotonic() - last_capture))):
                    break
                last_capture = time.monotonic()
                try:
                    inventory = load_inventory()
                except (SnapshotError, OSError, ValidationError):
                    yield Observation("incomplete", reason="inventory_unavailable")
                    break
                observation, mirror = _capture(client, inventory)
                observation.inventory_observed_at = getattr(load_inventory, "observed_at", None)
                yield observation
                if observation.status == "fresh":
                    backoff = retry_seconds
                resync_at = last_capture + resync_seconds
                while mirror is not None and not stop.is_set():
                    if time.monotonic() >= resync_at:
                        client.request("Ping")
                        break
                    events = client.listen_ordered(min(1, max(.01, resync_at - time.monotonic())))
                    if not events:
                        continue
                    try:
                        changed = mirror.apply(events)
                        if changed:
                            result = mirror.result()
                    except RestartRequired:
                        raise
                    except ResyncRequired as error:
                        yield Observation("incomplete", reason=str(error),
                                          inventory_observed_at=observation.inventory_observed_at)
                        break
                    if changed:
                        # One changed object must not renew the age of every other object.
                        yield Observation("fresh", result, observation.observed_at,
                                          observation.inventory_observed_at)
        except RestartRequired:
            yield Observation("offline", reason="ami_restart", inventory_observed_at=getattr(
                load_inventory, "observed_at", None))
        except (AMIError, SnapshotError, OSError, ValidationError):
            yield Observation("offline", inventory_observed_at=getattr(
                load_inventory, "observed_at", None))
        finally:
            if client is not None:
                client.close()
        if stop.wait(backoff):
            break
        backoff = min(30, backoff * 2)
