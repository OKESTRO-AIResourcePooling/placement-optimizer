# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
from okestro_alloc.algorithms import BY_SCHEDULER, priority, registry
from okestro_alloc.model import Pod, Snapshot, State

from cluster import CFG, node, pod


def run(nodes, running, pending):
    st = State(Snapshot(nodes, running, CFG))
    return priority.schedule(st, [Pod(p, CFG) for p in pending], CFG)


def test_high_priority_first_and_spread():
    plan = run([node("a", gpu=2), node("b", gpu=2)], [],
               [pod("low", gpu=1, priority=100, order=1, scheduler="okestro-priority"), pod("high", gpu=1, priority=1000, order=2, scheduler="okestro-priority")])
    assert [b[0].name for b in plan.binds] == ["high", "low"]
    assert plan.binds[0][1] != plan.binds[1][1]          # 여유가 가장 많은 노드로 흩어 놓는다


def test_preempts_lowest_priority_latest_first():
    running = [pod("old-low", gpu=1, priority=100, order=1, node_name="a", scheduler="okestro-priority"),
               pod("new-low", gpu=1, priority=100, order=2, node_name="a", scheduler="okestro-priority")]
    plan = run([node("a", gpu=2)], running, [pod("urgent", gpu=1, priority=1000, scheduler="okestro-priority")])
    (victim, by, why), = plan.preempts
    assert victim.name == "new-low" and by.name == "urgent"
    (p, n, info), = plan.binds
    assert n == "a" and info["rule"] == "낮은 우선순위 작업 선점" and info["preempted"][0]["pod"] == "new-low"


def test_no_preemption_of_equal_or_foreign_pods():
    running = [pod("same", gpu=1, priority=1000, node_name="a", scheduler="okestro-priority"),
               pod("foreign", gpu=1, priority=1, node_name="b", scheduler="default-scheduler")]
    plan = run([node("a", gpu=1), node("b", gpu=1)], running, [pod("urgent", gpu=1, priority=1000, scheduler="okestro-priority")])
    assert not plan.binds and not plan.preempts
    assert "선점할 수 있는 더 낮은 우선순위 작업 없음" in plan.pending[0][1]


def test_victims_only_those_that_free_needed_resource():
    running = [pod("cpu-only", cpu="1", priority=1, node_name="a", scheduler="okestro-priority"),
               pod("gpu-user", gpu=1, priority=50, node_name="a", scheduler="okestro-priority")]
    plan = run([node("a", gpu=1)], running, [pod("urgent", gpu=1, priority=1000, scheduler="okestro-priority")])
    assert [v.name for v, _, _ in plan.preempts] == ["gpu-user"]


def test_registry_has_three_algorithms():
    assert [e["key"] for e in registry()] == ["util", "milp", "priority"]
    assert set(BY_SCHEDULER) == {"okestro-util", "okestro-milp", "okestro-priority"}
