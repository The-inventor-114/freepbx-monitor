from types import SimpleNamespace

from collector.monitor import ACTIONS, observe
from tests.test_ami_monitor import FakeClient, NoWait
from tests.test_ami_snapshot import inventory


def test_continuous_updates_do_not_postpone_full_reconciliation(monkeypatch):
    clock = [0]
    monkeypatch.setattr("collector.monitor.time", SimpleNamespace(
        monotonic=lambda: clock[0], time=lambda: 1000 + clock[0]))
    client = FakeClient()

    def listen(seconds):
        clock[0] += 1
        return [{"Event": "ExtensionStatus", "Context": "ext-local", "Exten": "101",
                 "Status": str(clock[0] % 2)}]

    client.listen = listen
    observations = observe(lambda: client, inventory, stop=NoWait(), resync_seconds=3)
    first = next(observations)
    assert first.observed_at == 1000
    for _ in range(3):
        update = next(observations)
        assert update.status == "fresh"
        assert update.observed_at == first.observed_at
        assert len(client.requests) == len(ACTIONS)
    reconciled = next(observations)
    assert reconciled.status == "fresh"
    assert reconciled.observed_at == 1003
    assert client.requests.count("Ping") == 1
    assert client.requests.count("CoreShowChannels") == 2
    observations.close()
    assert client.closed


def test_queue_change_falls_back_to_complete_snapshot_without_guessing_counts():
    client = FakeClient()
    client.listen = lambda seconds: [{"Event": "QueueCallerJoin"}]
    observations = observe(lambda: client, inventory, stop=NoWait())
    assert next(observations).status == "fresh"
    invalid = next(observations)
    assert invalid.status == "incomplete"
    assert invalid.reason == "event_requires_snapshot"
    assert invalid.snapshot is None
    assert next(observations).status == "fresh"
    assert client.requests.count("QueueSummary") == 2
    observations.close()


def test_restart_reconnects_and_discards_old_channel_overlay():
    old = FakeClient()
    new = FakeClient()
    changes = iter([[{"Event": "Newchannel", "Uniqueid": "old-call"}],
                    [{"Event": "Shutdown"}]])
    old.listen = lambda seconds: next(changes)
    clients = iter([old, new])
    observations = observe(lambda: next(clients), inventory, stop=NoWait(), retry_seconds=0)
    assert next(observations).snapshot.data.channels == 2
    assert next(observations).snapshot.data.channels == 3
    offline = next(observations)
    assert offline.status == "offline" and offline.reason == "ami_restart"
    recovered = next(observations)
    assert recovered.status == "fresh"
    assert recovered.snapshot.data.channels == 2
    assert old.closed
    observations.close()
    assert new.closed
