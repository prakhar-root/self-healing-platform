import os
import time
from datetime import datetime, timezone

from kubernetes import client, config
from kubernetes.client.rest import ApiException


NAMESPACE = os.environ.get("SELF_HEALING_NAMESPACE", "self-healing")
MAX_REPLICAS = 3
VERIFY_TIMEOUT = 120

# Only allow remediation of explicitly approved Deployments.
ALLOWED_DEPLOYMENTS = {
    "remediation-demo",
}


def load_kubernetes_config():
    """Use in-cluster credentials inside Kubernetes, or kubeconfig locally."""
    try:
        config.load_incluster_config()
        print("Loaded in-cluster Kubernetes configuration")
    except config.ConfigException:
        config.load_kube_config()
        print("Loaded local kubeconfig")


load_kubernetes_config()

apps_api = client.AppsV1Api()


def validate_deployment(deployment_name):
    if deployment_name not in ALLOWED_DEPLOYMENTS:
        raise ValueError(
            f"Deployment '{deployment_name}' is not approved for remediation"
        )

    deployment = apps_api.read_namespaced_deployment(
        name=deployment_name,
        namespace=NAMESPACE,
    )

    return deployment


def verify_deployment(deployment_name, expected_replicas):
    """Wait until the Deployment has the expected ready replicas."""
    deadline = time.time() + VERIFY_TIMEOUT

    while time.time() < deadline:
        deployment = validate_deployment(deployment_name)

        ready = deployment.status.ready_replicas or 0
        available = deployment.status.available_replicas or 0
        desired = deployment.spec.replicas or 0

        if (
            desired == expected_replicas
            and ready >= expected_replicas
            and available >= expected_replicas
        ):
            return True

        time.sleep(3)

    return False


def restart_deployment(deployment_name):
    """Trigger a rolling restart through the Kubernetes API."""
    try:
        deployment = validate_deployment(deployment_name)

        annotation = {
            "spec": {
                "template": {
                    "metadata": {
                        "annotations": {
                            "self-healing/restarted-at": (
                                datetime.now(timezone.utc).isoformat()
                            )
                        }
                    }
                }
            }
        }

        apps_api.patch_namespaced_deployment(
            name=deployment_name,
            namespace=NAMESPACE,
            body=annotation,
        )

        expected_replicas = deployment.spec.replicas or 1

        if verify_deployment(deployment_name, expected_replicas):
            return {
                "action": "restarted",
                "deployment": deployment_name,
                "namespace": NAMESPACE,
                "status": "success",
            }

        return {
            "action": "restart",
            "deployment": deployment_name,
            "status": "failed",
            "reason": "Deployment did not become ready before timeout",
        }

    except (ApiException, ValueError) as error:
        return {
            "action": "restart",
            "deployment": deployment_name,
            "status": "failed",
            "reason": str(error),
        }


def scale_deployment(deployment_name):
    """Increase replicas by one, without exceeding MAX_REPLICAS."""
    try:
        deployment = validate_deployment(deployment_name)

        current_replicas = deployment.spec.replicas or 1

        if current_replicas >= MAX_REPLICAS:
            return {
                "action": "scale",
                "deployment": deployment_name,
                "status": "failed",
                "reason": f"Maximum replica limit ({MAX_REPLICAS}) reached",
            }

        desired_replicas = current_replicas + 1

        apps_api.patch_namespaced_deployment_scale(
            name=deployment_name,
            namespace=NAMESPACE,
            body={"spec": {"replicas": desired_replicas}},
        )

        if verify_deployment(deployment_name, desired_replicas):
            return {
                "action": "scaled",
                "deployment": deployment_name,
                "previous_replicas": current_replicas,
                "desired_replicas": desired_replicas,
                "status": "success",
            }

        return {
            "action": "scale",
            "deployment": deployment_name,
            "status": "failed",
            "reason": "New replicas did not become ready before timeout",
        }

    except (ApiException, ValueError) as error:
        return {
            "action": "scale",
            "deployment": deployment_name,
            "status": "failed",
            "reason": str(error),
        }
