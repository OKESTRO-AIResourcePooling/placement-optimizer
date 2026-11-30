# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
import itertools
import random

import pytest

from okestro_alloc.algorithms import milp
from okestro_alloc.model import Pod, Snapshot, State

from cluster import CFG, node, pod


@pytest.fixture(autouse=True)
def builtin_solver(monkeypatch):
    """테스트는 내장 해법으로 푼다 (OR-Tools 설치 여부와 무관하게 같은 조건)."""
    monkeypatch.setenv("ALLOC_MILP_SOLVER", "builtin")
    milp.warmup()
    yield
    milp.set_tie_break(None)


def model(nodes, pods, running=()):
    st = State(Snapshot(nodes, list(running), CFG))
    return st, milp.build(st, [Pod(p, CFG) for p in pods], CFG)


def brute_force(m):
    """모든 배치를 따져 얻은 최소 목적값."""
    choices = [list(range(len(m["nodes"]))) + [None]] * len(m["jobs"])
    return min(milp.evaluate(m, list(a))["objective"] for a in itertools.product(*choices) if milp.satisfies(m, list(a)))


def test_warmup_reports_builtin():
    assert milp.warmup() == "내장 분기한정법"


@pytest.mark.parametrize("seed", range(12))
def test_builtin_reaches_optimal_objective(seed):
    rnd = random.Random(seed)
    nodes = [node(f"n{i}", cpu=str(rnd.choice([8, 16, 32])), memory="64Gi", gpu=rnd.choice([1, 2, 4]), npu=rnd.choice([0, 1])) for i in range(3)]
    pods = []
    for j in range(rnd.randint(2, 5)):
        npu = rnd.random() < 0.2
        pods.append(pod(f"j{j}", cpu=str(rnd.choice([2, 4, 8])), memory="8Gi", gpu=0 if npu else rnd.choice([1, 2]), npu=1 if npu else 0,
                        size=rnd.choice([1, 2, 4, 8]), comm_group=rnd.choice([None, "g1", "g2"]), comm_cost=rnd.choice([1, 3]), order=j + 1))
    _, m = model(nodes, pods)
    assign, status, solver = milp.solve_builtin(m)
    assert status == "OPTIMAL" and milp.satisfies(m, assign)
    assert milp.evaluate(m, assign)["objective"] == pytest.approx(brute_force(m))


def test_comm_group_kept_together_when_it_pays():
    st, m = model([node("a", gpu=2), node("b", gpu=2)],
                  [pod("p1", gpu=1, size=1, comm_group="pipe", comm_cost=10, order=1), pod("p2", gpu=1, size=1, comm_group="pipe", comm_cost=10, order=2)])
    assign, _, _ = milp.solve(m)
    assert assign[0] == assign[1] is not None
    assert milp.evaluate(m, assign)["comm_cost"] == 0


def test_load_balanced_without_comm():
    _, m = model([node("a", gpu=2), node("b", gpu=2)], [pod("p1", gpu=1, size=4, order=1), pod("p2", gpu=1, size=4, order=2)])
    assign, _, _ = milp.solve(m)
    assert assign[0] != assign[1]
    assert milp.evaluate(m, assign)["max_load"] == pytest.approx(2.0)


def test_gpu_memory_limit():
    _, m = model([node("small", gpu=1, gpu_mem_mib=24564), node("big", gpu=1, gpu_mem_mib=97887)], [pod("t", gpu=1, gpu_mem_gib=40)])
    assign, _, _ = milp.solve(m)
    assert m["nodes"][assign[0]].name == "big"


def test_schedule_marks_unplaceable_jobs_pending():
    st = State(Snapshot([node("a", gpu=1)], [], CFG))
    plan = milp.schedule(st, [Pod(pod("p1", gpu=1, order=1), CFG), Pod(pod("p2", gpu=1, order=2), CFG)], CFG)
    assert len(plan.binds) == 1 and len(plan.pending) == 1
    assert "최적해에서 배치되지 않음" in plan.pending[0][1]
    assert plan.meta["status"] == "OPTIMAL" and plan.meta["unassigned"] == 1
    assert plan.binds[0][2]["rule"] == "MILP 최적해"


def test_existing_load_counts():
    _, m = model([node("a", gpu=1), node("b", gpu=1)], [pod("new", gpu=0, cpu="1", size=1)], running=[pod("old", gpu=0, cpu="1", node_name="a")])
    assert m["base"] == [0, 0]          # AI반도체를 쓰지 않는 파드는 부하에 넣지 않는다
    _, m = model([node("a", gpu=2), node("b", gpu=2)], [pod("new", gpu=1, size=3)], running=[pod("old", gpu=1, size=3, node_name="a")])
    assert m["base"] == [3, 0]
    assign, _, _ = milp.solve(m)
    assert m["nodes"][assign[0]].name == "b"


def test_tie_break_hook_used_only_when_valid():
    _, m = model([node("a", gpu=1), node("b", gpu=1)], [pod("p", gpu=1, size=1)])
    first, _, _ = milp.solve(m)
    other = 1 - first[0]
    milp.set_tie_break(lambda mm, a: [other])                 # 같은 목적값의 다른 최적해
    assert milp.solve(m)[0] == [other]
    milp.set_tie_break(lambda mm, a: [None])                  # 목적값이 나빠지는 배치는 쓰지 않는다
    assert milp.solve(m)[0] == first
    milp.set_tie_break(lambda mm, a: [5])                     # 없는 노드
    assert milp.solve(m)[0] == first


def test_ortools_backend_when_installed(monkeypatch):
    pytest.importorskip("ortools")
    monkeypatch.delenv("ALLOC_MILP_SOLVER")
    assert milp.warmup().startswith("Google OR-Tools")
    _, m = model([node("a", gpu=2), node("b", gpu=1)], [pod(f"p{i}", gpu=1, size=i + 1, order=i + 1) for i in range(3)])
    assign, status, solver = milp.solve_ortools(m)
    assert status == "OPTIMAL" and milp.satisfies(m, assign)
    assert milp.evaluate(m, assign)["objective"] == pytest.approx(milp.evaluate(m, milp.solve_builtin(m)[0])["objective"])
