"""In-memory prototype state. Reception uses server monotonic time."""

from backend.models import Telemetry


class TelemetryConflict(ValueError):
    """The caller must resynchronize; no conflicting message is applied."""


class State:
    def __init__(self):
        self.session = None
        self.session_started_at = 0
        self.sequence = 0
        self.last_received = None
        self.sources = {}

    def apply(self, packet: Telemetry, *, now: float, monotonic: float):
        new_session = self.session != packet.session_id
        if packet.session_started_at > now + 5:
            raise TelemetryConflict("session_in_future")
        if packet.observed_at is not None and packet.observed_at > now + 5:
            raise TelemetryConflict("sample_in_future")
        if new_session:
            if packet.session_started_at <= self.session_started_at:
                raise TelemetryConflict("retired_session")
            if packet.kind != "snapshot" or not packet.complete or packet.sequence != 1:
                raise TelemetryConflict("new_session_requires_full_snapshot")
        else:
            if packet.session_started_at != self.session_started_at:
                raise TelemetryConflict("session_start_changed")
            if packet.sequence <= self.sequence:
                raise TelemetryConflict("replayed_sequence")
            previous = self.sources.get(packet.source)
            if previous and packet.observed_at is not None:
                if packet.observed_at < previous["observed_at"]:
                    raise TelemetryConflict("backwards_sample_time")

        if new_session:
            self.sources = {}
            self.session = packet.session_id
            self.session_started_at = packet.session_started_at
            self.sequence = 0
        if packet.sequence != self.sequence + 1:
            for source in self.sources.values():
                source["complete"] = False
        if packet.kind == "snapshot":
            if packet.complete:
                self.sources[packet.source] = {
                    "data": packet.data.model_dump(mode="json"),
                    "observed_at": packet.observed_at,
                    "received_at": monotonic,
                    "initial_age": max(0, now - packet.observed_at),
                    "complete": True,
                }
            elif packet.source in self.sources:
                self.sources[packet.source]["complete"] = False
        self.sequence = packet.sequence
        self.last_received = monotonic

    def overview(self, *, now: float, monotonic: float):
        sources = {}
        for name in ("ami", "os"):
            source = self.sources.get(name)
            if source is None:
                sources[name] = {"status": "missing", "age_seconds": None, "data": None}
                continue
            age = max(0, monotonic - source["received_at"]) + source["initial_age"]
            status = "fresh" if age < 30 else "stale"
            if not source["complete"]:
                status = "incomplete"
            sources[name] = {
                "status": status, "age_seconds": round(age, 1),
                "observed_at": source["observed_at"], "data": source["data"],
            }
        age = None if self.last_received is None else max(0, monotonic - self.last_received)
        collector_status = "missing" if age is None else "fresh" if age < 30 else "stale"
        return {
            "demo": True, "server_time": now, "sequence": self.sequence,
            "collector": {"status": collector_status,
                          "age_seconds": None if age is None else round(age, 1)},
            "sources": sources,
        }
