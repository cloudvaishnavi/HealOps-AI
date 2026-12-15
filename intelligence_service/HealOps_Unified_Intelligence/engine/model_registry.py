
from pathlib import Path
import importlib.util
import sys
import hashlib
import threading

ROOT = Path(__file__).resolve().parents[1]
MODELS_DIR = ROOT / "models"

MODEL_INTERFACES = {
    1: ("anomaly_detector.py", "HealOpsAnomalyDetector"),
    2: ("log_classifier.py", "LogClassifier"),
    3: ("predictive_forecaster.py", "PredictiveForecaster"),
    4: ("root_cause_analyzer.py", "RootCauseAnalyzer"),
    5: ("recovery_intelligence.py", "RecoveryIntelligence"),
    6: ("uncertainty_engine.py", "UncertaintyEngine")
}


class ModelRegistry:

    def __init__(self):
        self.models = {}
        self.modules = {}
        self.lock = threading.RLock()

    def find_file(self, model_number, filename):

        directory = MODELS_DIR / f"HealOps_Model{model_number}"
        matches = list(directory.rglob(filename))

        if len(matches) != 1:
            raise RuntimeError(
                f"Model {model_number}: "
                f"Expected one {filename}, found {len(matches)}"
            )

        return matches[0]

    def load_all(self):

        with self.lock:

            for number, (filename, class_name) in MODEL_INTERFACES.items():

                if number in self.models:
                    continue

                path = self.find_file(number, filename)
                module_name = f"healops_runtime_model_{number}"

                spec = importlib.util.spec_from_file_location(
                    module_name, path
                )

                module = importlib.util.module_from_spec(spec)
                sys.modules[module_name] = module

                try:
                    spec.loader.exec_module(module)

                    model_class = getattr(module, class_name)

                    if number == 1:
                        instance = model_class(
                            model_path=self.find_file(
                                1, "anomaly_detector_v4.joblib"
                            )
                        )
                    else:
                        instance = model_class()

                    self.modules[number] = module
                    self.models[number] = instance

                except Exception:
                    sys.modules.pop(module_name, None)
                    raise

            return self

    def get(self, number):

        if number not in self.models:
            raise RuntimeError(f"Model {number} not loaded")

        return self.models[number]

    def health(self):

        return {
            "ready": len(self.models) == 6,
            "loaded_models": len(self.models),
            "total_models": 6,
            "components": {
                str(i): {
                    "class": MODEL_INTERFACES[i][1],
                    "loaded": i in self.models
                }
                for i in MODEL_INTERFACES
            },
            "recovery_authorized": False
        }


registry = ModelRegistry()
