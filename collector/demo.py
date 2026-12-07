"""Send fictional snapshots over loopback HTTP; never contacts a PBX."""

import argparse
import http.client
import json
import os
import time
from uuid import uuid4


def ami_data(step=0):
    states = ["idle", "busy", "ringing", "idle", "unknown", "held", "idle", "idle"]
    states[0] = ["idle", "ringing", "busy", "idle"][step % 4]
    extensions = [
        {"id": str(100 + index), "name": name,
         "availability": "unavailable" if index == 5 else "available",
         "occupancy": states[index - 1]}
        for index, name in enumerate([
            "Приёмная", "Отдел продаж", "Склад", "Бухгалтерия",
            "Переговорная", "Поддержка", "Кабинет 1", "Кабинет 2",
        ], start=1)
    ]
    trunks = [
        {"id": "trunk-a", "name": "Демо · основной", "technology": "PJSIP",
         "availability": "available", "registration": "not_required", "disabled": False},
        {"id": "trunk-b", "name": "Демо · резерв", "technology": "IAX2",
         "availability": "unavailable", "registration": "not_required", "disabled": False},
        {"id": "trunk-c", "name": "Демо · отключённый", "technology": "PJSIP",
         "availability": "unknown", "registration": "unknown", "disabled": True},
    ]
    return {"extensions": extensions, "trunks": trunks, "channels": 4,
            "queues": [{"id": "demo-queue", "name": "Демо · очередь",
                        "callers": 0, "members": 0, "available": 0}]}


class Sender:
    def __init__(self, token):
        self.token = token
        self.reset()

    def reset(self):
        self.session_id = str(uuid4())
        self.started = time.time()
        self.sequence = 0

    def send(self, source=None, data=None, complete=True):
        self.sequence += 1
        packet = {"schema_version": "1", "pbx_id": "demo-pbx",
                  "session_id": self.session_id, "session_started_at": self.started,
                  "sequence": self.sequence, "kind": "heartbeat" if source is None else "snapshot"}
        if source:
            packet.update(source=source, data=data, observed_at=time.time(), complete=complete)
        connection = http.client.HTTPConnection("127.0.0.1", 8765, timeout=3)
        try:
            connection.request("POST", "/internal/telemetry", json.dumps(packet),
                               {"Authorization": f"Bearer {self.token}",
                                "Content-Type": "application/json"})
            response = connection.getresponse()
            response.read(4096)
            if response.status != 202:
                raise ConnectionError(f"Telemetry HTTP {response.status}")
        finally:
            connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["normal", "ami-outage", "offline", "partial"],
                        default="normal")
    parser.add_argument("--duration", type=int, default=0, help="Seconds; 0 runs until Ctrl+C")
    args = parser.parse_args()
    token = os.environ.get("PANEL_INGEST_TOKEN", "")
    if len(token) < 32:
        raise SystemExit("PANEL_INGEST_TOKEN is required (at least 32 characters)")
    sender = Sender(token)
    started = time.monotonic()
    step = 0
    print(f"Synthetic collector: {args.scenario}; no PBX connection", flush=True)
    while args.duration == 0 or time.monotonic() - started < args.duration:
        elapsed = time.monotonic() - started
        outage = 10 <= elapsed % 65 < 45
        try:
            if args.scenario == "offline" and outage:
                time.sleep(1)
                continue
            if sender.sequence == 0 or step % 5 == 0:
                if not (args.scenario == "ami-outage" and outage and sender.sequence > 0):
                    sender.send("ami", ami_data(step // 5),
                                complete=not (args.scenario == "partial" and outage))
                sender.send("os", {"cpu_percent": 12 + step % 9,
                                   "memory_percent": 34, "disk_percent": 28})
            sender.send()
        except (OSError, http.client.HTTPException) as error:
            print(f"Collector unavailable: {type(error).__name__}; retrying with full snapshots",
                  flush=True)
            sender.reset()
        step += 1
        time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
