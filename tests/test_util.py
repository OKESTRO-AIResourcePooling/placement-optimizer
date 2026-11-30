# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
from okestro_alloc.algorithms import registry, util
from okestro_alloc.model import Pod, Snapshot, State

from cluster import CFG, node, pod


def state(nodes, running=()):
    return State(Snapshot(nodes, list(running), CFG))


def test_packs_onto_busier_node():
    """이미 쓰이는 노드부터 채워 빈 노드를 남긴다."""
    st = state([node("g1", gpu=2), node("g2", gpu=2)], [pod("busy", gpu=1, node_name="g2")])
    plan = util.schedule(st, [Pod(pod("t", gpu=1), CFG)], CFG)
    (p, n, info), = plan.binds
    assert n == "g2" and info["score"] == max(info["scores"].values())


def test_queue_order_and_capacity():
    st = state([node("g1", gpu=1), node("g2", gpu=1)])
    pods = [Pod(pod("second", gpu=1, order=2), CFG), Pod(pod("first", gpu=1, order=1), CFG), Pod(pod("third", gpu=1, order=3), CFG)]
    plan = util.schedule(st, pods, CFG)
    assert [b[0].name for b in plan.binds] == ["first", "second"]
    assert {b[1] for b in plan.binds} == {"g1", "g2"}
    (p, why), = plan.pending
    assert p.name == "third" and "배치할 수 있는 노드 없음" in why and "g1:" in why


def test_accelerator_kind_respected():
    st = state([node("gpu", gpu=1), node("npu", npu=1)])
    plan = util.schedule(st, [Pod(pod("n", npu=1), CFG)], CFG)
    assert plan.binds[0][1] == "npu"


def test_registry_entry():
    (e,) = [x for x in registry() if x["key"] == "util"]
    assert e["scheduler"] == "okestro-util" and e["name"]
