# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""클러스터 상태 모델: 자원 수량 해석, 노드·파드 보기, 여유 자원 계산."""
import json
import os

from . import PREFIX

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

_BIN = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "Pi": 2**50, "Ei": 2**60}
_DEC = {"k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15, "E": 1e18}


def _number(text, kind, q):
    """접미사를 뗀 수 부분을 실수로 바꾼다. 해석할 수 없거나 음수·무한대이면 원래 값과 함께 ValueError 를 낸다."""
    try:
        v = float(text)
    except ValueError:
        raise ValueError(f"{kind} 수량을 해석할 수 없다: {q!r}") from None
    if v != v or v in (float("inf"), float("-inf")) or v < 0:
        raise ValueError(f"{kind} 수량은 0 이상의 유한한 값이어야 한다: {q!r}")
    return v


def cpu_milli(q):
    """Kubernetes CPU 수량 → 밀리코어."""
    s = str(q).strip()
    if s.endswith("m"):
        return int(round(_number(s[:-1], "CPU", q)))
    return int(round(_number(s, "CPU", q) * 1000))


def mem_bytes(q):
    """Kubernetes 메모리 수량 → 바이트 (이진 접미사 Ki~Ei, 십진 접미사 k~E, 지수 표기 지원)."""
    s = str(q).strip()
    for suf, mul in _BIN.items():
        if s.endswith(suf):
            return int(_number(s[:-2], "메모리", q) * mul)
    for suf, mul in _DEC.items():
        if s.endswith(suf):
            return int(_number(s[:-1], "메모리", q) * mul)
    if s.endswith("m"):
        return int(_number(s[:-1], "메모리", q) / 1000)
    return int(_number(s, "메모리", q))


def quantity(res, q):
    """리소스 이름에 맞는 단위의 숫자 (cpu: 밀리코어, memory: 바이트, 그 밖: 개수)."""
    if res == "cpu":
        return cpu_milli(q)
    if res == "memory":
        return mem_bytes(q)
    return int(float(str(q)))


def load_config(path=None):
    path = path or os.environ.get("ALLOC_CONFIG") or os.path.join(ROOT, "conf", "accelerators.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class Node:
    def __init__(self, obj, cfg):
        md, spec, st = obj["metadata"], obj.get("spec", {}), obj.get("status", {})
        self.name = md["name"]
        self.labels = md.get("labels", {})
        self.taints = spec.get("taints", [])
        self.unschedulable = bool(spec.get("unschedulable"))
        self.ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in st.get("conditions", []))
        self.control_plane = "node-role.kubernetes.io/control-plane" in self.labels or "node-role.kubernetes.io/master" in self.labels
        self.simulated = md.get("annotations", {}).get("kwok.x-k8s.io/node") == "fake"     # KWOK 가짜 노드(리허설용)
        self.info = st.get("nodeInfo", {})
        alloc = st.get("allocatable", {})
        self.alloc = {"cpu": cpu_milli(alloc.get("cpu", "0")), "memory": mem_bytes(alloc.get("memory", "0"))}
        self.accels = []          # 이 노드의 AI반도체: [{resource, kind, product, count, mem_mib}]
        for a in cfg["accelerators"]:
            n = int(float(alloc.get(a["resource"], "0")))
            if n <= 0:
                continue
            self.alloc[a["resource"]] = n
            mem = self.labels.get(a.get("memoryLabel", ""), "")
            self.accels.append({"resource": a["resource"], "kind": a["kind"], "count": n,
                                "product": self.labels.get(a.get("productLabel", ""), a.get("defaultProduct", a["resource"])),
                                "mem_mib": int(mem) if str(mem).isdigit() else None})

    @property
    def accel_total(self):
        return sum(a["count"] for a in self.accels)

    def accel(self, resource):
        return next((a for a in self.accels if a["resource"] == resource), None)


class Pod:
    def __init__(self, obj, cfg):
        md, spec, st = obj["metadata"], obj.get("spec", {}), obj.get("status", {})
        self.obj = obj
        self.ns, self.name, self.uid = md.get("namespace", "default"), md["name"], md.get("uid", "")
        self.key = f"{self.ns}/{self.name}"
        self.labels, self.ann = md.get("labels", {}), md.get("annotations", {})
        self.created = md.get("creationTimestamp", "")
        self.deleting = "deletionTimestamp" in md
        self.scheduler = spec.get("schedulerName", "default-scheduler")
        self.node = spec.get("nodeName") or None
        self.phase = st.get("phase", "Pending")
        self.priority = int(spec.get("priority") or 0)
        self.tolerations = spec.get("tolerations", [])
        self.node_selector = spec.get("nodeSelector", {})
        res = {}
        for c in spec.get("containers", []):
            r = c.get("resources", {})
            req = dict(r.get("limits", {}))
            req.update(r.get("requests", {}))
            for k, v in req.items():
                if k in ("cpu", "memory") or any(a["resource"] == k for a in cfg["accelerators"]):
                    res[k] = res.get(k, 0) + quantity(k, v)
        self.req = res
        self.accel_req = {k: v for k, v in res.items() if k not in ("cpu", "memory")}
        # 작업 속성 (어노테이션·라벨)
        g = lambda k, d=None: self.ann.get(PREFIX + k, d)
        self.job = self.labels.get(PREFIX + "job", self.name)
        self.bundle = self.labels.get(PREFIX + "bundle")
        self.bundle_size = int(g("bundle-size", 0) or 0)
        self.order = int(g("order", 0) or 0)
        self.gpu_mem_gib = float(g("gpu-mem-gib", 0) or 0)
        self.size = float(g("size", 1) or 1)
        self.comm_group = g("comm-group")
        self.comm_cost = float(g("comm-cost", 1) or 1)

    @property
    def active(self):
        """노드 자원을 차지하고 있는 파드인가."""
        return self.node is not None and self.phase not in ("Succeeded", "Failed")

    @property
    def queue_key(self):
        """대기열 순서: 제출 순서(order) → 생성 시각 → 이름."""
        return (self.order or 10**9, self.created, self.name)


class Snapshot:
    """한 시점의 클러스터 상태."""

    def __init__(self, node_objs, pod_objs, cfg):
        self.cfg = cfg
        self.nodes = {n.name: n for n in (Node(o, cfg) for o in node_objs)}
        self.pods = [Pod(o, cfg) for o in pod_objs]

    @classmethod
    def load(cls, cfg):
        from . import kube
        return cls(kube.nodes(), kube.pods(), cfg)

    def used(self, node):
        u = {}
        for p in self.pods:
            if p.active and p.node == node:      # 삭제 중인 파드도 사라질 때까지는 자원을 차지한다
                for k, v in p.req.items():
                    u[k] = u.get(k, 0) + v
        return u


def tolerates(pod, taint):
    for t in pod.tolerations:
        if t.get("effect") and t["effect"] != taint.get("effect"):
            continue
        if t.get("operator", "Equal") == "Exists":
            if not t.get("key") or t["key"] == taint.get("key"):
                return True
        elif t.get("key") == taint.get("key") and t.get("value", "") == taint.get("value", ""):
            return True
    return False


class State:
    """알고리즘이 계산에 쓰는 작업용 상태 (여유 자원을 배치·회수하며 갱신한다)."""

    def __init__(self, snap):
        self.snap, self.cfg = snap, snap.cfg
        self.nodes = [snap.nodes[k] for k in sorted(snap.nodes)]
        self.free = {}
        for n in self.nodes:
            u = snap.used(n.name)
            self.free[n.name] = {k: v - u.get(k, 0) for k, v in n.alloc.items()}
        self.on_node = {n.name: [p for p in snap.pods if p.active and p.node == n.name and not p.deleting] for n in self.nodes}

    # ---- 배치 가능 조건 (모든 알고리즘 공통) ----
    def static_ok(self, pod, node):
        """노드 상태·테인트·노드 선택자·AI반도체 종류·GPU 메모리 조건. (ok, 사유)"""
        if not node.ready:
            return False, "노드 준비 안 됨"
        if node.unschedulable:
            return False, "배치 중지 노드"
        for t in node.taints:
            if t.get("effect") in ("NoSchedule", "NoExecute") and not tolerates(pod, t):
                return False, f"테인트 {t.get('key')}"
        for k, v in pod.node_selector.items():
            if node.labels.get(k) != v:
                return False, f"노드 선택자 {k}"
        for res in pod.accel_req:
            a = node.accel(res)
            if not a:
                return False, f"{res} 없음"
            if pod.gpu_mem_gib and a["mem_mib"] is not None and a["mem_mib"] < pod.gpu_mem_gib * 1024:
                return False, f"{a['kind']} 메모리 부족({a['mem_mib'] / 1024:.0f}GiB < {pod.gpu_mem_gib:g}GiB)"
        return True, ""

    def fits(self, pod, node):
        f = self.free[node.name]
        for k, v in pod.req.items():
            if f.get(k, 0) < v:
                return False, f"{k} 부족"
        return True, ""

    def feasible(self, pod, node):
        ok, why = self.static_ok(pod, node)
        return (ok, why) if not ok else self.fits(pod, node)

    def place(self, pod, node):
        f = self.free[node.name]
        for k, v in pod.req.items():
            f[k] = f.get(k, 0) - v
        self.on_node[node.name].append(pod)

    def remove(self, pod):
        f = self.free[pod.node]
        for k, v in pod.req.items():
            f[k] = f.get(k, 0) + v
        self.on_node[pod.node] = [p for p in self.on_node[pod.node] if p.key != pod.key]

    def util(self, node, extra=None):
        """배치 후 사용률 (AI반도체, CPU, 메모리). extra: 더할 요청."""
        f, a = self.free[node.name], node.alloc
        ex = extra or {}
        used = lambda k: a.get(k, 0) - f.get(k, 0) + ex.get(k, 0)
        acc_keys = [x["resource"] for x in node.accels]
        acc_tot = sum(a[k] for k in acc_keys)
        acc_used = sum(used(k) for k in acc_keys)
        return {"accelerator": acc_used / acc_tot if acc_tot else 0.0,
                "cpu": used("cpu") / a["cpu"] if a.get("cpu") else 0.0,
                "memory": used("memory") / a["memory"] if a.get("memory") else 0.0}


class Plan:
    """알고리즘 한 번의 계산 결과."""

    def __init__(self):
        self.binds = []       # [(pod, node_name, info)]
        self.preempts = []    # [(victim_pod, by_pod, 사유)]
        self.pending = []     # [(pod, 사유)]
        self.meta = {}
