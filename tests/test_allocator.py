# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""스케줄러 본체: kubectl 대신 메모리 안의 가짜 클러스터로 한 주기를 돌린다."""
import json

import pytest

from okestro_alloc import PREFIX, REGISTRY_CM, allocator, kube
from okestro_alloc.algorithms import milp
from okestro_alloc.model import Snapshot

from cluster import CFG, node, pod


class FakeCluster:
    def __init__(self, nodes, pods):
        self.nodes, self.pods = nodes, {p["metadata"]["name"]: p for p in pods}
        self.calls = []

    def install(self, mp):
        mp.setattr(Snapshot, "load", classmethod(lambda cls, cfg: cls(self.nodes, list(self.pods.values()), cfg)))
        mp.setattr(kube, "apply", lambda obj: self.calls.append(("apply", obj)) or "applied")
        mp.setattr(kube, "event", lambda p, reason, msg, type_="Normal", component="": self.calls.append(("event", p["metadata"]["name"], reason)))
        mp.setattr(kube, "patch", self.patch)
        mp.setattr(kube, "bind", self.bind)
        mp.setattr(kube, "delete", self.delete)
        mp.setattr(kube, "get_or_none", lambda args: self.pods.get(args[1]) if args[0] == "pod" else None)

    def patch(self, kind, name, body, namespace=None, check=True):
        self.calls.append(("patch", kind, name))
        if kind == "pod" and name in self.pods:
            self.pods[name]["metadata"]["annotations"].update(body["metadata"]["annotations"])

    def bind(self, ns, name, node_name):
        self.calls.append(("bind", name, node_name))
        self.pods[name]["spec"]["nodeName"] = node_name
        self.pods[name]["status"]["phase"] = "Running"

    def delete(self, kind, name, namespace=None, grace=None, wait=False, check=False):
        self.calls.append(("delete", name))
        self.pods.pop(name, None)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("ALLOC_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("ALLOC_MILP_SOLVER", "builtin")
    milp.warmup()

    def make(nodes, pods):
        c = FakeCluster(nodes, pods)
        c.install(monkeypatch)
        return c, allocator.Allocator(CFG)
    return make


def decisions(tmp_path):
    return [json.loads(x) for x in (tmp_path / "decisions.jsonl").read_text().splitlines()]


def test_register_writes_registry_configmap(setup):
    c, al = setup([node("a", gpu=1)], [])
    al.register()
    (_, objs), = [x for x in c.calls if x[0] == "apply"]
    cm = next(o for o in objs if o["kind"] == "ConfigMap")
    assert cm["metadata"]["name"] == REGISTRY_CM
    assert [a["key"] for a in json.loads(cm["data"]["algorithms"])] == ["util", "milp", "priority"]
    assert cm["data"]["state"] == "running"


def test_cycle_binds_each_scheduler_with_its_algorithm(setup, tmp_path):
    c, al = setup([node("a", gpu=2), node("b", gpu=2)],
                  [pod("u1", gpu=1, scheduler="okestro-util"), pod("m1", gpu=1, scheduler="okestro-milp"),
                   pod("other", gpu=1, scheduler="default-scheduler")])
    assert al.cycle() == 2
    binds = {x[1]: x[2] for x in c.calls if x[0] == "bind"}
    assert set(binds) == {"u1", "m1"}
    for name, algo in (("u1", "util"), ("m1", "milp")):
        ann = c.pods[name]["metadata"]["annotations"]
        assert ann[PREFIX + "algorithm"] == algo
        assert json.loads(ann[PREFIX + "decision"])["algorithm"] == algo
    assert {d["pod"].split("/")[1] for d in decisions(tmp_path) if d["type"] == "bind"} == {"u1", "m1"}


def test_pending_reason_recorded_once(setup, tmp_path):
    c, al = setup([node("a", gpu=1)], [pod("big", gpu=4, scheduler="okestro-util")])
    al.cycle()
    al.cycle()
    pend = [d for d in decisions(tmp_path) if d["type"] == "pending"]
    assert len(pend) == 1 and "배치할 수 있는 노드 없음" in pend[0]["reason"]
    assert PREFIX + "pending-reason" in c.pods["big"]["metadata"]["annotations"]


def test_preemption_evicts_then_binds(setup):
    running = pod("low", gpu=1, priority=100, node_name="a", scheduler="okestro-priority")
    c, al = setup([node("a", gpu=1)], [running, pod("high", gpu=1, priority=1000, scheduler="okestro-priority")])
    assert al.cycle() == 2
    kinds = [x[0] for x in c.calls if x[0] in ("delete", "bind")]
    assert kinds == ["delete", "bind"]
    assert ("event", "low", "Preempted") in c.calls


def test_bundle_waits_until_complete(setup):
    def member(name):
        p = pod(name, gpu=1, scheduler="okestro-milp", created=allocator.kube.now_iso())
        p["metadata"]["labels"][PREFIX + "bundle"] = "run-1"
        p["metadata"]["annotations"][PREFIX + "bundle-size"] = "2"
        return p
    c, al = setup([node("a", gpu=2)], [member("j1")])
    assert al.cycle() == 0                       # 묶음 2개 중 1개만 도착
    c.pods["j2"] = member("j2")
    assert al.cycle() == 2
