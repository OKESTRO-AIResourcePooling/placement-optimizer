#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
#
# 리허설용 Kubernetes 클러스터 (KWOK)
#   실제 kube-apiserver·etcd·kube-controller-manager를 이 PC에서 띄우고, 노드와 kubelet만 KWOK이 흉내 낸다.
#   자원할당 스케줄러와 시험 도구는 실제 클러스터와 같은 Kubernetes API(kubectl)로 동작한다.
#   kwokctl·kubectl이 PATH에 있어야 한다 (dev/bin/ 에 두어도 된다). 정식 시험은 실제 AI반도체 서버 클러스터에서 한다.
#
#   dev/kwok-cluster.sh up       클러스터 생성 + 가짜 노드 3대(제어 1, GPU·NPU 1, GPU 1) 등록
#   dev/kwok-cluster.sh down     클러스터 삭제
#   dev/kwok-cluster.sh env      이 클러스터를 쓰는 환경 변수 (dev/kwok-cluster.sh env > conf/env.local)
#   dev/kwok-cluster.sh status   노드 상태
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export KWOK_WORKDIR="${KWOK_WORKDIR:-$HERE/.kwok}"
export PATH="$HERE/bin:$PATH"
export KUBECONFIG="$KWOK_WORKDIR/kubeconfig"
NAME="${KWOK_CLUSTER:-aipool-rehearsal}"
export KWOK_KUBE_VERSION="${KWOK_KUBE_VERSION:-v1.35.9}"
extra=()
[ -x "$HERE/bin/kwok" ] && extra+=(--kwok-controller-binary "$HERE/bin/kwok")
case "${1:-}" in
  up)
    mkdir -p "$KWOK_WORKDIR"
    kwokctl create cluster --name "$NAME" --runtime binary --config "$HERE/kwok-stages.yaml" \
      --kubeconfig "$KUBECONFIG" ${extra[@]+"${extra[@]}"} --wait 120s
    kubectl apply -f "$HERE/nodes.yaml"
    kubectl wait --for=condition=Ready node --all --timeout=60s
    kubectl get nodes -o wide ;;
  down)   kwokctl delete cluster --name "$NAME" --kubeconfig "$KUBECONFIG" ;;
  env)    echo "export KUBECONFIG=$KUBECONFIG"; echo "export PATH=$HERE/bin:\$PATH" ;;
  status) kubectl get nodes -o wide ;;
  *) sed -n '5,13p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
