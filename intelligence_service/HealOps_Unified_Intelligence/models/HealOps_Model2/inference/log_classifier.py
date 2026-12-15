
import re
import hashlib
import joblib
import numpy as np
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = PROJECT_ROOT / "models" / "log_classifier_v4.joblib"


FAILURE_CLASSES = {0: 'NORMAL',
 1: 'API_FAILURE',
 2: 'DATABASE_FAILURE',
 3: 'RESOURCE_MISSING',
 4: 'CONFIGURATION_ERROR',
 5: 'TIMEOUT',
 6: 'MEMORY_PRESSURE',
 7: 'CPU_OVERLOAD',
 8: 'NETWORK_FAILURE',
 9: 'DEPENDENCY_FAILURE',
 10: 'PERMISSION_ERROR',
 11: 'STORAGE_FAILURE'}

V4_EVIDENCE_PATTERNS = {'API_FAILURE': ['\\bhttp(?:/\\d(?:\\.\\d)?)?\\s*(?:status\\s*(?:code)?\\s*[:=]?\\s*)?(?:500|501|502|503|505)\\b',
                 '\\bstatus(?:[_ '
                 ']code)?\\s*[:=]?\\s*(?:500|501|502|503|505)\\b',
                 'internal server error',
                 'bad gateway',
                 '(?:endpoint|controller|route|handler).*(?:exception|crashed|failed)',
                 '(?:api|response).*serialization failed'],
 'CONFIGURATION_ERROR': ['jsondecodeerror',
                         'configuration.*(?:invalid|failed|error)',
                         'invalid.*(?:configuration|settings|port)',
                         'environment variable.*(?:missing|undefined)',
                         'malformed.*(?:yaml|json|toml)'],
 'CPU_OVERLOAD': ['cpu.*(?:overload|saturation|throttling)',
                  'cpu.*(?:high|exceeded|limit)',
                  'processor.*(?:utilization|contention)',
                  'cpu quota exhausted'],
 'DATABASE_FAILURE': ['(?:postgres(?:ql)?|mysql|sqlite|mongodb|sqlalchemy|jdbc|database|sql).*(?:failed|locked|error|exhausted|aborted|rejected|deadlock)',
                      'no such table',
                      'database connection.*(?:unavailable|refused)',
                      'database.*(?:invalid column|connection limit)'],
 'DEPENDENCY_FAILURE': ['(?:upstream|downstream|dependent).*(?:unavailable|failed|offline|unhealthy)',
                        'dependency.*(?:failed|unavailable|offline)',
                        'microservice.*(?:unavailable|not responding)',
                        'interservice.*failed'],
 'MEMORY_PRESSURE': ['outofmemoryerror',
                     'out of memory',
                     '\\boom\\b',
                     'memoryerror',
                     'heap.*(?:exhausted|failed)',
                     'memory.*(?:pressure|limit|allocation failed)',
                     'cannot allocate memory'],
 'NETWORK_FAILURE': ['dns.*(?:failed|error|nxdomain)',
                     'network.*(?:unreachable|failure|down)',
                     'no route to host',
                     'tcp.*(?:reset|disconnected)',
                     'packet loss',
                     'socket transport'],
 'NORMAL': ['\\b(?:http|status)\\s*[:=]?\\s*20[0-9]\\b',
            '(?:completed|finished|started|initialized|established).*successfully',
            '(?:started|initialized|completed).*normally',
            'without (?:errors|exceptions|faults)',
            '(?:health|readiness|liveness|startup).*checks?.*passed',
            'exit code (?:0|zero)\\b',
            'ready to serve'],
 'PERMISSION_ERROR': ['permissionerror',
                      'permission denied',
                      'access denied',
                      '\\beacces\\b',
                      'insufficient privileges',
                      'http\\s*403',
                      'accessdeniedexception',
                      'insufficient (?:access )?privileges',
                      '(?:access|authorization).*denied',
                      'forbidden',
                      'status\\s*[:=]?\\s*403\\b',
                      '(?:permissions|security policy).*prevented',
                      'access control.*rejected'],
 'RESOURCE_MISSING': ['filenotfounderror',
                      'templatenotfound',
                      '\\benoent\\b',
                      'no such file',
                      '(?:file|template|asset|resource).*(?:missing|not '
                      'found|absent)'],
 'STORAGE_FAILURE': ['\\benospc\\b',
                     'no space left',
                     'disk quota exceeded',
                     'disk.*(?:full|capacity exceeded)',
                     'filesystem.*(?:read.only|insufficient free space)',
                     'storage.*(?:write failed|capacity exhausted)',
                     'read[- ]only filesystem',
                     'filesystem.*read[- ]only',
                     'storage.*(?:quota|capacity|volume).*exhausted',
                     'disk.*(?:allocation failed|insufficient space)',
                     'storage device.*write failed',
                     'filesystem.*unable to allocate',
                     'persistent.*volume.*capacity'],
 'TIMEOUT': ['timeout',
             'timed out',
             'deadline.*(?:exceeded|expired)',
             'http\\s*504',
             'gateway timeout',
             '\\bhttp\\s*504\\b',
             'status\\s*[:=]?\\s*504\\b',
             'execution deadline',
             'maximum allowed execution time',
             'response.*not received.*timeout']}

V4_AMBIGUOUS_PATTERNS = ['connection refused',
 'service unavailable',
 'unexpected error occurred',
 'operation failed',
 'unknown error',
 'request failed',
 'internal error',
 'something went wrong',
 'connection failed',
 'connection interrupted',
 'connection lost',
 'component unavailable',
 'component failed',
 'request unsuccessful',
 'application encountered a problem',
 'unable to complete operation',
 'an unspecified exception occurred',
 'something failed unexpectedly',
 'component encountered an issue',
 'error',
 'failed',
 'unavailable']

V4_CONFIDENCE_THRESHOLD = 0.55

V4_MARGIN_THRESHOLD = 0.15

V4_EVIDENCE_FLOOR = 0.2


EXPECTED_MODEL_SHA256 = "876baf9c0cc56d00dde3c180143108c7cabcd6061e9b9d39ff401905b9c9a2ff"

if not MODEL_PATH.exists():
    raise FileNotFoundError(
        f"Model artifact missing: {MODEL_PATH}"
    )

actual_hash = hashlib.sha256(
    MODEL_PATH.read_bytes()
).hexdigest()

if actual_hash != EXPECTED_MODEL_SHA256:
    raise RuntimeError(
        "Model integrity verification failed"
    )

v4_classifier = joblib.load(MODEL_PATH)


def normalize_log(message):

    text = str(message).lower()

    # Remove ISO timestamps
    text = re.sub(
        r"\d{4}-\d{2}-\d{2}t"
        r"\d{2}:\d{2}:\d{2}"
        r"(?:\.\d+)?"
        r"(?:z|[+-]\d{2}:\d{2})?",
        " ",
        text
    )

    # Remove request identifiers
    text = re.sub(
        r"request_id=\d+",
        " ",
        text
    )

    # Remove log level and service metadata
    text = re.sub(
        r"\[(?:info|warn|error|critical|debug)\]",
        " ",
        text
    )

    text = re.sub(
        r"\[[a-z0-9_-]+-service\]",
        " ",
        text
    )

    # Normalize IP addresses
    text = re.sub(
        r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
        " ip_address ",
        text
    )

    # Normalize filesystem paths
    text = re.sub(
        r"(?:/[a-z0-9_.-]+){2,}",
        " file_path ",
        text
    )

    # Normalize variable numbers
    text = re.sub(
        r"\b\d+(?:\.\d+)?\b",
        " number ",
        text
    )

    # Normalize whitespace
    text = re.sub(r"\s+", " ", text)

    return text.strip()


def extract_log_evidence_v4(message):

    if not isinstance(message, str):
        return {}

    text = message.lower()

    evidence = {}

    for category, patterns in V4_EVIDENCE_PATTERNS.items():

        matches = []

        for pattern in patterns:

            for match in re.finditer(pattern, text):

                matches.append({
                    "pattern": pattern,
                    "matched_text": match.group(0)
                })

        if matches:
            evidence[category] = matches

    return evidence


def is_ambiguous_log_v4(message):

    if not isinstance(message, str):
        return True

    text = message.lower().strip()

    text = re.sub(
        r"[^\w\s]",
        " ",
        text
    )

    text = re.sub(
        r"\s+",
        " ",
        text
    ).strip()

    if not text:
        return True

    if text in V4_AMBIGUOUS_PATTERNS:
        return True

    if len(text.split()) <= 2:

        evidence = extract_log_evidence_v4(message)

        if not evidence:
            return True

    return False


def classify_log_v4(message):

    def response(
        category,
        status,
        confidence=0.0,
        margin=0.0,
        evidence=None,
        reason="",
        candidate=None,
        decision_source="NONE",
        category_probability=None
    ):

        return {
            "model_id": "healops_model_2",
            "version": "4.0.0",
            "category": category,
            "status": status,
            "confidence": float(confidence),
            "margin": float(margin),
            "candidate_category": candidate,
            "category_probability": (
                float(category_probability)
                if category_probability is not None
                else None
            ),
            "decision_source": decision_source,
            "evidence": evidence or {},
            "reason": reason,
            "recovery_authorized": False,
            "recommended_next_step": (
                "ROOT_CAUSE_ANALYSIS"
                if status == "CLASSIFIED"
                and category != "NORMAL"
                else "CONTINUE_MONITORING"
                if category == "NORMAL"
                else "COLLECT_MORE_EVIDENCE"
            )
        }

    # Input protection
    if not isinstance(message, str) or not message.strip():

        return response(
            "UNKNOWN",
            "ABSTAIN",
            reason="Empty or invalid log input"
        )

    normalized = normalize_log(message)

    if not normalized.strip():

        return response(
            "UNKNOWN",
            "ABSTAIN",
            reason="No usable normalized text"
        )

    # Trained ML prediction
    probs = v4_classifier.predict_proba(
        [normalized]
    )[0]

    order = np.argsort(probs)[::-1]

    best, second = order[:2]

    def class_name(value):

        if str(value) in FAILURE_CLASSES.values():
            return str(value)

        return FAILURE_CLASSES[int(value)]

    category = class_name(
        v4_classifier.classes_[best]
    )

    confidence = float(probs[best])

    margin = float(
        probs[best] - probs[second]
    )

    probability_map = {
        class_name(label): float(prob)
        for label, prob in zip(
            v4_classifier.classes_,
            probs
        )
    }

    evidence = extract_log_evidence_v4(message)

    # Ambiguity protection
    if is_ambiguous_log_v4(message):

        return response(
            "UNKNOWN",
            "ABSTAIN",
            confidence,
            margin,
            evidence,
            "Insufficient context to identify failure",
            category
        )

    # Multiple failure categories
    if len(evidence) > 1:

        return response(
            "UNKNOWN",
            "ABSTAIN",
            confidence,
            margin,
            evidence,
            "Multiple possible failure categories",
            category
        )

    # Single technical evidence category
    if len(evidence) == 1:

        evidence_category = next(iter(evidence))

        evidence_probability = probability_map.get(
            evidence_category,
            0.0
        )

        # Evidence and ML agree
        if category == evidence_category:

            if (
                confidence >= V4_EVIDENCE_FLOOR
                and margin >= V4_MARGIN_THRESHOLD
            ):

                return response(
                    category,
                    "CLASSIFIED",
                    confidence,
                    margin,
                    evidence,
                    "ML prediction corroborated by technical evidence",
                    category,
                    "ML_AND_EVIDENCE",
                    confidence
                )

        # Explicit standardized technical signatures
        text = message.lower()

        strong_signatures = {
            "API_FAILURE": (
                r"\bhttp\s*(?:status\s*[:=]?\s*)?"
                r"(?:500|501|502|503|505)\b"
                r"|internal server error"
            ),
            "TIMEOUT": r"\bhttp\s*504\b|gateway timeout",
            "PERMISSION_ERROR": (
                r"\bhttp\s*403\b|accessdeniedexception"
                r"|\beacces\b|permissionerror"
            ),
            "STORAGE_FAILURE": (
                r"\benospc\b|no space left on device"
                r"|read[- ]only filesystem"
            ),
            "RESOURCE_MISSING": (
                r"filenotfounderror|templatenotfound|\benoent\b"
            ),
            "MEMORY_PRESSURE": (
                r"outofmemoryerror|out of memory|\boom\b"
            ),
            "CONFIGURATION_ERROR": r"jsondecodeerror",
            "NORMAL": (
                r"\b(?:http|status)\s*[:=]?\s*20[0-9]\b"
                r"|without errors|started normally"
            )
        }

        signature = strong_signatures.get(
            evidence_category
        )

        if signature and re.search(signature, text):

            return response(
                evidence_category,
                "CLASSIFIED",
                confidence,
                margin,
                evidence,
                "Explicit technical signature detected",
                category,
                "TECHNICAL_SIGNATURE",
                evidence_probability
            )

        # Do not silently override other conflicting ML predictions
        if category != evidence_category:

            return response(
                "UNKNOWN",
                "ABSTAIN",
                confidence,
                margin,
                evidence,
                "ML prediction conflicts with technical evidence",
                category
            )

    # High-confidence ML classification
    if (
        confidence >= V4_CONFIDENCE_THRESHOLD
        and margin >= V4_MARGIN_THRESHOLD
    ):

        return response(
            category,
            "CLASSIFIED",
            confidence,
            margin,
            evidence,
            "ML confidence and margin accepted",
            category,
            "ML",
            confidence
        )

    # Safe abstention
    return response(
        "UNKNOWN",
        "ABSTAIN",
        confidence,
        margin,
        evidence,
        "Insufficient classification confidence",
        category
    )



def classify_log(message):
    """
    Classify an application log using HealOps Model 2 V4.

    This function never authorizes recovery.
    """
    return classify_log_v4(message)


class LogClassifier:

    model_id = "healops_model_2"
    version = "4.0.0"

    def predict(self, message):
        return classify_log(message)

    def predict_batch(self, messages):
        return [
            classify_log(message)
            for message in messages
        ]
