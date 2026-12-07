"""Read an isolated, bounded FreePBX metadata exporter. Never reuse a failed read."""

import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError, model_validator

from backend.models import Count, Model, Timestamp
from collector.snapshot import Inventory, SnapshotError

MAX_BYTES = 1024 * 1024
TIMEOUT = 10


class InventoryDocument(Model):
    schema_version: Literal["1"]
    source: Literal["freepbx"]
    complete: bool = Field(strict=True)
    observed_at: Timestamp
    unmapped_devices: Count
    inventory: Inventory

    @model_validator(mode="after")
    def require_complete(self):
        if not self.complete:
            raise ValueError("incomplete_inventory")
        return self


def decode_document(content: bytes):
    if len(content) > MAX_BYTES:
        raise SnapshotError("inventory_size")
    try:
        document = InventoryDocument.model_validate_json(content)
    except ValidationError:
        raise SnapshotError("inventory_invalid") from None
    age = time.time() - document.observed_at
    if age < -5 or age > 60:
        raise SnapshotError("inventory_time")
    return document


class InventorySource:
    def __init__(self):
        self.observed_at = None
        self.unmapped_devices = None

    def _command(self):
        executable = shutil.which("php")
        if executable is None:
            raise SnapshotError("php_unavailable")
        script = Path(__file__).resolve().with_name("export_freepbx.php")
        return [executable, "-d", "display_errors=0", "-d", "log_errors=0", str(script)]

    def _export(self):
        process = None
        timer = None
        timed_out = threading.Event()
        try:
            process = subprocess.Popen(self._command(), stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

            def expire():
                timed_out.set()
                try:
                    process.kill()
                except OSError:
                    pass

            timer = threading.Timer(TIMEOUT, expire)
            timer.daemon = True
            timer.start()
            content = process.stdout.read(MAX_BYTES + 1)
            if len(content) > MAX_BYTES:
                raise SnapshotError("inventory_size")
            code = process.wait(timeout=1)
            if timed_out.is_set() or code != 0:
                raise SnapshotError("inventory_export_failed")
            return content
        except (OSError, subprocess.TimeoutExpired):
            raise SnapshotError("inventory_export_failed") from None
        finally:
            if timer is not None:
                timer.cancel()
                timer.join(timeout=1)
            if process is not None:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=1)
                process.stdout.close()

    def __call__(self):
        self.observed_at = None
        self.unmapped_devices = None
        document = decode_document(self._export())
        self.observed_at = document.observed_at
        self.unmapped_devices = document.unmapped_devices
        return document.inventory
