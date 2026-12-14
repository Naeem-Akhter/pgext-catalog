#!/usr/bin/env bash
# Import the packed rock into the local Canonical Kubernetes node, so no registry is needed.
set -euo pipefail
cd "$(dirname "$0")/.."
rock=$(ls pgext-catalog_*.rock)
rockcraft.skopeo --insecure-policy copy "oci-archive:$rock" \
  docker-archive:/tmp/pgext-catalog.tar:docker.io/library/pgext-catalog:0.1.0
sudo /snap/k8s/current/bin/ctr --address /run/containerd/containerd.sock -n k8s.io \
  images import /tmp/pgext-catalog.tar
rm /tmp/pgext-catalog.tar
