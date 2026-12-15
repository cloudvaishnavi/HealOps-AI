
import json
import hashlib
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CalibrationStore:

    def __init__(self, directory=None):

        self.directory = Path(
            directory or ROOT / "configs" / "calibrations"
        )

        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def get_path(self, application_id, service_id):

        identity = json.dumps([
            application_id,
            service_id
        ])

        key = hashlib.sha256(
            identity.encode()
        ).hexdigest()

        return self.directory / f"{key}.json"

    def save(self, application_id, service_id, profile):

        path = self.get_path(application_id, service_id)

        record = {
            "application_id": application_id,
            "service_id": service_id,
            "profile": profile
        }

        with self.lock:

            temporary = path.with_suffix(".tmp")

            temporary.write_text(
                json.dumps(record, indent=2)
            )

            temporary.replace(path)

        return profile

    def load(self, application_id, service_id):

        path = self.get_path(application_id, service_id)

        with self.lock:

            if not path.exists():
                return None

            record = json.loads(path.read_text())

        if (
            record["application_id"] != application_id
            or record["service_id"] != service_id
        ):
            raise RuntimeError("Calibration identity mismatch")

        return record["profile"]
