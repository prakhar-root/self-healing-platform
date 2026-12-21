pipeline {
    agent any

    options {
        timestamps()
        disableConcurrentBuilds()
    }

    environment {
        KUBE_TOOL_IMAGE = 'dtzar/helm-kubectl:3.16.4'
        KUBE_NAMESPACE = 'self-healing'
        KIND_NODE = 'devops-lab-control-plane'
    }

    stages {
        stage('Checkout') {
            steps {
                checkout scm
                echo 'Source code checked out successfully.'
            }
        }

        stage('Python Tests') {
            steps {
                sh '''
                    set -e
                    echo "===== RUNNING PYTHON TESTS ====="

                    docker run --rm \
                      --volumes-from jenkins \
                      -w "$WORKSPACE" \
                      python:3.12-slim \
                      sh -c "pip install --no-cache-dir -r requirements-test.txt && python -m pytest tests/ -v"
                '''
            }
        }

        stage('Build Docker Images') {
            steps {
                sh '''
                    set -e
                    echo "===== BUILDING APPLICATION IMAGES ====="

                    bash Docker/build_images.sh

                    docker image inspect self-healing/alert-ingestion:latest
                    docker image inspect self-healing/correlation-engine:latest
                    docker image inspect self-healing/remediation-service:latest
                '''
            }
        }

        stage('Load Images into Kind') {
            steps {
                sh '''
                    set -e
                    echo "===== LOADING IMAGES INTO KIND ====="

                    bash -o pipefail -c \
                      'docker save self-healing/alert-ingestion:latest | docker exec -i "$KIND_NODE" ctr -n k8s.io images import -'

                    bash -o pipefail -c \
                      'docker save self-healing/correlation-engine:latest | docker exec -i "$KIND_NODE" ctr -n k8s.io images import -'

                    bash -o pipefail -c \
                      'docker save self-healing/remediation-service:latest | docker exec -i "$KIND_NODE" ctr -n k8s.io images import -'
                '''
            }
        }

        stage('Helm Deploy to Kubernetes') {
            steps {
                sh '''
                    set -e
                    echo "===== VALIDATING HELM CHART ====="

                    docker run --rm \
                      --network kind \
                      --volumes-from jenkins \
                      -e KUBECONFIG=/var/jenkins_home/.kube/config \
                      -w "$WORKSPACE" \
                      "$KUBE_TOOL_IMAGE" \
                      helm lint helm/self-healing

                    echo "===== DEPLOYING TO KUBERNETES ====="

                    docker run --rm \
                      --network kind \
                      --volumes-from jenkins \
                      -e KUBECONFIG=/var/jenkins_home/.kube/config \
                      -w "$WORKSPACE" \
                      "$KUBE_TOOL_IMAGE" \
                      helm upgrade --install self-healing helm/self-healing \
                        -n "$KUBE_NAMESPACE" \
                        --wait \
                        --timeout 180s
                '''
            }
        }

        stage('Verify Kubernetes Deployment') {
            steps {
                sh '''
                    set -e
                    echo "===== VERIFYING DEPLOYMENT ROLLOUTS ====="

                    docker run --rm \
                      --network kind \
                      --volumes-from jenkins \
                      -e KUBECONFIG=/var/jenkins_home/.kube/config \
                      "$KUBE_TOOL_IMAGE" \
                      kubectl rollout status deployment/alert-ingestion -n "$KUBE_NAMESPACE" --timeout=120s

                    docker run --rm \
                      --network kind \
                      --volumes-from jenkins \
                      -e KUBECONFIG=/var/jenkins_home/.kube/config \
                      "$KUBE_TOOL_IMAGE" \
                      kubectl rollout status deployment/correlation-engine -n "$KUBE_NAMESPACE" --timeout=120s

                    docker run --rm \
                      --network kind \
                      --volumes-from jenkins \
                      -e KUBECONFIG=/var/jenkins_home/.kube/config \
                      "$KUBE_TOOL_IMAGE" \
                      kubectl rollout status deployment/remediation-service -n "$KUBE_NAMESPACE" --timeout=120s

                    echo "===== FINAL KUBERNETES STATUS ====="

                    docker run --rm \
                      --network kind \
                      --volumes-from jenkins \
                      -e KUBECONFIG=/var/jenkins_home/.kube/config \
                      "$KUBE_TOOL_IMAGE" \
                      kubectl get deployments,pods,services -n "$KUBE_NAMESPACE"
                '''
            }
        }

        stage('Verify Monitoring Stack') {
            steps {
                sh """
                    set -e
                    echo "===== VERIFYING MONITORING STACK ====="

                    docker run --rm --network kind --volumes-from jenkins \\
                      -e KUBECONFIG=/var/jenkins_home/.kube/config \\
                      "$KUBE_TOOL_IMAGE" \\
                      kubectl rollout status deployment/prometheus -n "$KUBE_NAMESPACE" --timeout=180s

                    docker run --rm --network kind --volumes-from jenkins \\
                      -e KUBECONFIG=/var/jenkins_home/.kube/config \\
                      "$KUBE_TOOL_IMAGE" \\
                      kubectl rollout status deployment/alertmanager -n "$KUBE_NAMESPACE" --timeout=180s

                    docker run --rm --network kind --volumes-from jenkins \\
                      -e KUBECONFIG=/var/jenkins_home/.kube/config \\
                      "$KUBE_TOOL_IMAGE" \\
                      kubectl rollout status deployment/blackbox-exporter -n "$KUBE_NAMESPACE" --timeout=180s

                    docker run --rm --network kind --volumes-from jenkins \\
                      -e KUBECONFIG=/var/jenkins_home/.kube/config \\
                      "$KUBE_TOOL_IMAGE" \\
                      kubectl rollout status deployment/grafana -n "$KUBE_NAMESPACE" --timeout=180s

                    echo "===== MONITORING STACK READY ====="
                """
            }

        }
    }

    post {
        success {
            echo 'CI/CD SUCCESS: Tests passed, images built, and Helm deployment verified.'
        }
        failure {
            echo 'CI/CD FAILED: Check the failed stage in the Jenkins console output.'
        }
        always {
            echo 'Self-Healing Infrastructure Pipeline completed.'
        }
    }
}
