# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""테스트용 합성 클러스터: Kubernetes API 객체 모양의 노드·파드를 만든다."""
from okestro_alloc import PREFIX

CFG = {
    "accelerators": [
        {"resource": "nvidia.com/gpu", "kind": "GPU", "productLabel": "nvidia.com/gpu.product", "memoryLabel": "nvidia.com/gpu.memory"},
        {"resource": "furiosa.ai/rngd", "kind": "NPU", "productLabel": "furiosa.ai/npu.product", "defaultProduct": "RNGD"},
    ],
    "weights": {"accelerator": 0.6, "cpu": 0.2, "memory": 0.2},
    "milp": {"commWeight": 1.0},
}


def node(name, cpu="32", memory="128Gi", gpu=0, npu=0, gpu_mem_mib=None, product="GPU-A", ready=True, taints=None, labels=None, control=False):
    alloc = {"cpu": cpu, "memory": memory, "pods": "110"}
    lab = {"kubernetes.io/hostname": name}
    if gpu:
        alloc["nvidia.com/gpu"] = str(gpu)
        lab["nvidia.com/gpu.product"] = product
        if gpu_mem_mib:
            lab["nvidia.com/gpu.memory"] = str(gpu_mem_mib)
    if npu:
        alloc["furiosa.ai/rngd"] = str(npu)
    if control:
        lab["node-role.kubernetes.io/control-plane"] = ""
    lab.update(labels or {})
    return {"metadata": {"name": name, "labels": lab, "annotations": {}},
            "spec": {"taints": taints or []},
            "status": {"allocatable": alloc, "conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}


def pod(name, cpu="4", memory="16Gi", gpu=0, npu=0, node_name=None, phase=None, scheduler="okestro-util", priority=0, order=0,
        size=1, gpu_mem_gib=None, comm_group=None, comm_cost=1, ns="alloc-test", created="2026-11-30T00:00:00Z"):
    res = {"cpu": cpu, "memory": memory}
    if gpu:
        res["nvidia.com/gpu"] = str(gpu)
    if npu:
        res["furiosa.ai/rngd"] = str(npu)
    ann = {PREFIX + "size": str(size)}
    if order:
        ann[PREFIX + "order"] = str(order)
    if gpu_mem_gib:
        ann[PREFIX + "gpu-mem-gib"] = str(gpu_mem_gib)
    if comm_group:
        ann[PREFIX + "comm-group"] = comm_group
        ann[PREFIX + "comm-cost"] = str(comm_cost)
    spec = {"schedulerName": scheduler, "priority": priority, "containers": [{"name": "w", "resources": {"requests": res, "limits": res}}]}
    if node_name:
        spec["nodeName"] = node_name
    return {"metadata": {"name": name, "namespace": ns, "uid": "uid-" + name, "labels": {PREFIX + "job": name}, "annotations": ann,
                         "creationTimestamp": created},
            "spec": spec, "status": {"phase": phase or ("Running" if node_name else "Pending")}}
