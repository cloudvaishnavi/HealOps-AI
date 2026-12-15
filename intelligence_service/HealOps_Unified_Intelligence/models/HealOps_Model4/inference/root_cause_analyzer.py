
import math
import numpy as np
import networkx as nx

from collections import defaultdict

MODEL_ID = 'healops_model_4'
MODEL_VERSION = '1.0.0'
SERVICE_TYPES = ['FRONTEND', 'API', 'DATABASE', 'CACHE', 'STORAGE', 'AUTHENTICATION', 'NOTIFICATION', 'EXTERNAL_SERVICE', 'NETWORK', 'CONFIGURATION', 'WORKER', 'MESSAGE_QUEUE']
HEALTH_STATES = ['HEALTHY', 'DEGRADED', 'FAILED', 'UNKNOWN']
EVIDENCE_TYPES = ['HEALTH_CHECK', 'LOG_CLASSIFICATION', 'ANOMALY_DETECTION', 'FORECAST_WARNING', 'DEPENDENCY_FAILURE', 'RESOURCE_CHECK', 'CONFIGURATION_CHECK', 'DATABASE_CHECK', 'PROCESS_CHECK', 'NETWORK_CHECK']
EVIDENCE_WEIGHTS = {'HEALTH_CHECK': 0.9, 'LOG_CLASSIFICATION': 0.75, 'ANOMALY_DETECTION': 0.65, 'FORECAST_WARNING': 0.25, 'DEPENDENCY_FAILURE': 0.6, 'RESOURCE_CHECK': 0.95, 'CONFIGURATION_CHECK': 0.95, 'DATABASE_CHECK': 0.95, 'PROCESS_CHECK': 0.95, 'NETWORK_CHECK': 0.85}
ROOT_CAUSE_THRESHOLD = 0.65
AMBIGUITY_MARGIN = 0.12
MAX_ROOT_CAUSES = 5
DIRECT_EVIDENCE_TYPES = {'NETWORK_CHECK', 'CONFIGURATION_CHECK', 'PROCESS_CHECK', 'DATABASE_CHECK', 'RESOURCE_CHECK'}
VALID_EVIDENCE_STATES = {'FAILURE', 'WARNING', 'HEALTHY'}

def build_dependency_graph(services, dependencies):

    graph = nx.DiGraph()

    for service in services:

        service_id = service["id"]

        if service_id in graph:

            raise ValueError(
                f"Duplicate service: {service_id}"
            )

        if service["type"] not in SERVICE_TYPES:

            raise ValueError(
                f"Unsupported service type: {service['type']}"
            )

        graph.add_node(
            service_id,
            **service
        )

    for dependency in dependencies:

        source = dependency["source"]
        target = dependency["target"]

        if source not in graph or target not in graph:

            raise ValueError(
                "Dependency references unknown service"
            )

        if source == target:

            raise ValueError(
                "Self-dependency is not permitted"
            )

        graph.add_edge(
            source,
            target,
            critical=dependency.get(
                "critical", True
            )
        )

    return graph


def analyze_dependencies(graph, service_id):

    if service_id not in graph:

        raise ValueError("Unknown service")

    return {
        "service": service_id,

        "direct_dependencies": sorted(
            graph.successors(service_id)
        ),

        "all_dependencies": sorted(
            nx.descendants(graph, service_id)
        ),

        "direct_dependents": sorted(
            graph.predecessors(service_id)
        ),

        "all_dependents": sorted(
            nx.ancestors(graph, service_id)
        ),

        "blast_radius": len(
            nx.ancestors(graph, service_id)
        )
    }


def create_evidence(
    service_id,
    evidence_type,
    state,
    confidence=1.0,
    message=""
):

    if evidence_type not in EVIDENCE_WEIGHTS:
        raise ValueError("Invalid evidence type")

    if state not in VALID_EVIDENCE_STATES:
        raise ValueError("Invalid evidence state")

    confidence = float(confidence)

    if not math.isfinite(confidence):
        raise ValueError("Invalid confidence")

    if not 0 <= confidence <= 1:
        raise ValueError("Confidence outside valid range")

    return {
        "service_id": service_id,
        "type": evidence_type,
        "state": state,
        "confidence": confidence,
        "message": str(message)
    }


def process_evidence(graph, evidence):

    grouped = defaultdict(dict)

    for item in evidence:

        service_id = item["service_id"]

        if service_id not in graph:
            raise ValueError("Unknown evidence service")

        validated = create_evidence(
            service_id,
            item["type"],
            item["state"],
            item.get("confidence", 1.0),
            item.get("message", "")
        )

        key = (
            validated["type"],
            validated["state"]
        )

        previous = grouped[service_id].get(key)

        if (
            previous is None
            or validated["confidence"]
            > previous["confidence"]
        ):
            grouped[service_id][key] = validated

    return {
        service: list(items.values())
        for service, items in grouped.items()
    }


def critical_dependency_graph(graph):

    critical_graph = nx.DiGraph()

    critical_graph.add_nodes_from(
        graph.nodes(data=True)
    )

    critical_graph.add_edges_from([
        (source, target, attributes)
        for source, target, attributes
        in graph.edges(data=True)
        if attributes.get("critical", True)
    ])

    return critical_graph


def analyze_failure_propagation(
    graph,
    root_service,
    health_states
):

    critical_graph = critical_dependency_graph(
        graph
    )

    potential_impact = set(
        nx.ancestors(graph, root_service)
    )

    critical_impact = set(
        nx.ancestors(
            critical_graph,
            root_service
        )
    )

    observed_impact = {
        service
        for service in potential_impact
        if health_states.get(service) in {
            "FAILED", "DEGRADED"
        }
    }

    paths = []

    for service in sorted(observed_impact):

        path = nx.shortest_path(
            graph,
            service,
            root_service
        )

        paths.append({
            "affected_service": service,
            "root_candidate": root_service,
            "dependency_path": path,
            "distance": len(path) - 1
        })

    return {
        "root_service": root_service,
        "potentially_affected_services":
            sorted(potential_impact),
        "critical_dependents":
            sorted(critical_impact),
        "observed_affected_services":
            sorted(observed_impact),
        "potential_blast_radius":
            len(potential_impact),
        "observed_blast_radius":
            len(observed_impact),
        "propagation_paths": paths
    }


def score_root_candidates(
    graph,
    health_states,
    grouped_evidence
):

    candidates = []

    critical_graph = critical_dependency_graph(
        graph
    )

    direct_failure_services = set()

    for service, items in grouped_evidence.items():

        if any(
            item["type"] in DIRECT_EVIDENCE_TYPES
            and item["state"] == "FAILURE"
            and item["confidence"] >= 0.70
            for item in items
        ):

            direct_failure_services.add(service)

    for service in graph.nodes:

        items = grouped_evidence.get(service, [])

        health = health_states.get(
            service, "UNKNOWN"
        )

        positive = [
            EVIDENCE_WEIGHTS[item["type"]]
            * item["confidence"]
            for item in items
            if item["state"] == "FAILURE"
        ]

        negative = [
            EVIDENCE_WEIGHTS[item["type"]]
            * item["confidence"]
            for item in items
            if item["state"] == "HEALTHY"
        ]

        warnings = [
            EVIDENCE_WEIGHTS[item["type"]]
            * item["confidence"]
            for item in items
            if item["state"] == "WARNING"
        ]

        direct_failure = (
            service in direct_failure_services
        )

        evidence_strength = max(
            positive, default=0.0
        )

        healthy_strength = max(
            negative, default=0.0
        )

        warning_strength = max(
            warnings, default=0.0
        )

        health_score = {
            "FAILED": 1.0,
            "DEGRADED": 0.6,
            "UNKNOWN": 0.0,
            "HEALTHY": 0.0
        }[health]

        downstream_failures = sorted(
            dependency
            for dependency
            in nx.descendants(
                critical_graph, service
            )
            if dependency in direct_failure_services
        )

        propagation = analyze_failure_propagation(
            graph,
            service,
            health_states
        )

        impact_score = min(
            propagation["observed_blast_radius"] / 3,
            1.0
        )

        corroboration = min(
            max(len(positive) - 1, 0) * 0.04,
            0.12
        )

        score = (
            0.55 * evidence_strength
            + 0.20 * health_score
            + 0.15 * float(direct_failure)
            + 0.10 * impact_score
            + 0.05 * warning_strength
            + corroboration
            - 0.40 * healthy_strength
        )

        if downstream_failures and not direct_failure:
            score -= 0.35

        if health == "HEALTHY" and not direct_failure:
            score -= 0.20

        contradictory = (
            evidence_strength >= 0.65
            and healthy_strength >= 0.65
        ) or (
            health == "HEALTHY"
            and direct_failure
        )

        score = float(
            np.clip(score, 0.0, 1.0)
        )

        candidates.append({
            "service_id": service,
            "service_type": graph.nodes[service]["type"],
            "health": health,
            "root_cause_score": round(score, 4),
            "direct_failure_evidence": direct_failure,
            "contradictory_evidence": contradictory,
            "failed_dependencies": downstream_failures,
            "evidence": items,
            "propagation": propagation
        })

    return sorted(
        candidates,
        key=lambda item: (
            -item["root_cause_score"],
            item["service_id"]
        )
    )


def diagnose_root_cause(
    services,
    dependencies,
    health_states,
    evidence
):

    def abstain(reason, candidates=None):

        return {
            "model_id": MODEL_ID,
            "version": MODEL_VERSION,
            "status": "ABSTAIN",
            "root_causes": [],
            "candidates": candidates or [],
            "reason": reason,
            "recovery_authorized": False,
            "recommended_next_step":
                "COLLECT_MORE_EVIDENCE"
        }

    try:

        graph = build_dependency_graph(
            services,
            dependencies
        )

        if not graph.nodes:
            return abstain("Empty application topology")

        if not nx.is_directed_acyclic_graph(graph):
            return abstain(
                "Cyclic topology requires additional analysis"
            )

        if not isinstance(health_states, dict):
            return abstain("Invalid health-state input")

        for service, state in health_states.items():

            if service not in graph:
                return abstain("Unknown health-state service")

            if state not in HEALTH_STATES:
                return abstain("Invalid health state")

        grouped = process_evidence(
            graph,
            evidence
        )

        ranked = score_root_candidates(
            graph,
            health_states,
            grouped
        )

        candidates = ranked[:MAX_ROOT_CAUSES]

        has_failure = any(
            state in {"FAILED", "DEGRADED"}
            for state in health_states.values()
        ) or any(
            item["state"] == "FAILURE"
            for items in grouped.values()
            for item in items
        )

        if not has_failure:

            all_healthy = all(
                health_states.get(service) == "HEALTHY"
                for service in graph.nodes
            )

            if not all_healthy:
                return abstain(
                    "Incomplete application health evidence",
                    candidates
                )

            return {
                "model_id": MODEL_ID,
                "version": MODEL_VERSION,
                "status": "NO_FAILURE_DETECTED",
                "root_causes": [],
                "candidates": candidates,
                "recovery_authorized": False,
                "recommended_next_step":
                    "CONTINUE_MONITORING"
            }

        eligible = [
            item for item in ranked
            if item["root_cause_score"]
                >= ROOT_CAUSE_THRESHOLD
            and not item["contradictory_evidence"]
            and not (
                item["failed_dependencies"]
                and not item["direct_failure_evidence"]
            )
        ]

        if not eligible:

            return abstain(
                "Insufficient reliable root-cause evidence",
                candidates
            )

        if any(
            item["contradictory_evidence"]
            and item["root_cause_score"] >= 0.40
            for item in ranked
        ):

            return abstain(
                "Conflicting diagnostic evidence",
                candidates
            )

        primary = eligible[0]

        confirmed_candidates = [
            item for item in eligible
            if item["direct_failure_evidence"]
        ]

        independent_roots = []

        for candidate in confirmed_candidates:

            related = any(
                nx.has_path(
                    graph,
                    candidate["service_id"],
                    other["service_id"]
                )
                or nx.has_path(
                    graph,
                    other["service_id"],
                    candidate["service_id"]
                )
                for other in confirmed_candidates
                if other["service_id"]
                    != candidate["service_id"]
            )

            if not related:
                independent_roots.append(candidate)

        if len(independent_roots) >= 2:

            roots = independent_roots[
                :MAX_ROOT_CAUSES
            ]

            status = "MULTIPLE_ROOT_CAUSES"

        else:

            if len(eligible) > 1:

                margin = (
                    primary["root_cause_score"]
                    - eligible[1]["root_cause_score"]
                )

                if margin < AMBIGUITY_MARGIN:

                    return abstain(
                        "Competing root-cause candidates",
                        candidates
                    )

            roots = [primary]

            status = "ROOT_CAUSE_IDENTIFIED"

        return {
            "model_id": MODEL_ID,
            "version": MODEL_VERSION,
            "status": status,
            "root_causes": roots,
            "candidates": candidates,
            "reason":
                "Evidence-supported dependency analysis",
            "score_type":
                "HEURISTIC_EVIDENCE_SCORE",
            "recovery_authorized": False,
            "recommended_next_step":
                "EVALUATE_RECOVERY_POLICY"
        }

    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        nx.NetworkXException
    ):

        return abstain(
            "Invalid topology or diagnostic evidence"
        )




class RootCauseAnalyzer:

    model_id = MODEL_ID
    version = MODEL_VERSION

    def predict(
        self,
        services,
        dependencies,
        health_states,
        evidence
    ):

        return diagnose_root_cause(
            services,
            dependencies,
            health_states,
            evidence
        )
