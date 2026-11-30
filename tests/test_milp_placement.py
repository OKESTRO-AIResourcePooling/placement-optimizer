# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
import itertools
import random

import pytest

from okestro_alloc.planning import Job, Node, solve_placement
from okestro_alloc.planning.milp_placement import _comm_cost, _exec_cost


def brute(jobs, nodes, rate):
    best = float("inf")
    for combo in itertools.product(nodes, repeat=len(jobs)):
        mem = {n.name: 0 for n in nodes}
        cnt = {n.name: 0 for n in nodes}
        for j, n in zip(jobs, combo):
            mem[n.name] += j.mem_mib
            cnt[n.name] += 1
        if any(mem[n.name] > n.mem_mib or cnt[n.name] > n.slots for n in nodes):
            continue
        assign = {j.name: n.name for j, n in zip(jobs, combo)}
        best = min(best, sum(_exec_cost(j, n) for j, n in zip(jobs, combo)) + _comm_cost(jobs, assign, rate))
    return best


def test_pipeline_kept_together():
    jobs = [Job("p0", 30000, 1.0, "pipe", 500), Job("p1", 30000, 1.0, "pipe", 500), Job("p2", 30000, 1.0, "pipe", 500),
            Job("s0", 20000, 0.5), Job("s1", 20000, 0.5), Job("s2", 45000, 2.0)]
    nodes = [Node("gpu-a", 96000, 4, 1.0), Node("gpu-b", 96000, 4, 1.2), Node("npu-c", 64000, 4, 1.5)]
    p = solve_placement(jobs, nodes, comm_rate=0.01)
    assert p.optimal and len({p.assignment[j] for j in ("p0", "p1", "p2")}) == 1
    assert p.cost == pytest.approx(p.exec_cost + p.comm_cost)
    used = {}
    for j in jobs:
        used[p.assignment[j.name]] = used.get(p.assignment[j.name], 0) + j.mem_mib
    assert all(used.get(n.name, 0) <= n.mem_mib for n in nodes)


@pytest.mark.parametrize("seed", range(10))
def test_matches_exhaustive_search(seed):
    rnd = random.Random(seed)
    jobs = [Job(f"j{i}", rnd.choice([8000, 16000, 24000, 40000]), rnd.choice([0.5, 1.0, 2.0]), rnd.choice(["", "g1", "g2"]), rnd.choice([0, 200, 800]))
            for i in range(rnd.randint(3, 6))]
    nodes = [Node("a", 64000, 3, 1.0), Node("b", 48000, 2, 1.3), Node("c", 80000, 4, 1.6)]
    rate = 0.01
    exp = brute(jobs, nodes, rate)
    if exp == float("inf"):
        with pytest.raises(ValueError):
            solve_placement(jobs, nodes, rate)
        return
    p = solve_placement(jobs, nodes, rate)
    assert p.optimal and p.cost == pytest.approx(exp, abs=1e-6)


def test_slots_limit():
    nodes = [Node("a", 10**6, slots=1, cost_per_compute=1.0), Node("b", 10**6, slots=2, cost_per_compute=5.0)]
    p = solve_placement([Job("x", 1), Job("y", 1)], nodes)
    assert sorted(p.assignment.values()) == ["a", "b"]


def test_infeasible_raises():
    with pytest.raises(ValueError):
        solve_placement([Job("x", 200000)], [Node("a", 96000)])


def test_search_limit_returns_feasible_approximation():
    jobs = [Job(f"j{i}", 1000 * (i + 1), 1.0 + i % 3, "g" if i % 2 else "", 100) for i in range(9)]
    nodes = [Node(f"n{k}", 20000, 4, 1.0 + 0.1 * k) for k in range(4)]
    p = solve_placement(jobs, nodes, max_nodes=50)
    assert not p.optimal and set(p.assignment) == {j.name for j in jobs}
