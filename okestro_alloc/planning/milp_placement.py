# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""혼합 정수 계획법(MILP) 기반 LLM 작업 배치 최적화 모듈.

LLM 학습·추론 작업을 GPU 노드에 배치할 때 작업 크기(필요 GPU 메모리·연산량), 노드 간 통신 비용(같은
파이프라인에 속한 작업을 다른 노드에 두면 발생), 노드별 GPU 메모리 제한을 함께 고려해 총비용(실행 비용 +
통신 비용)을 최소화하는 배치를 구한다. 결정 변수는 x[j,n] ∈ {0,1}(작업 j를 노드 n에), 제약은
각 작업 정확히 한 노드·노드별 메모리 합 ≤ 용량·동시 작업 수 ≤ 슬롯이다. 해법은 자체 구현한 분기 한정법
(branch and bound): 실행 비용 하한 + 통신 비용 하한으로 가지치기하고, first-fit-decreasing 초기해로 상계를 잡는다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass
class Job:
    name: str
    mem_mib: int                 # 필요 GPU 메모리
    compute: float = 1.0         # 상대 연산량 (실행 비용 계수)
    group: str = ""              # 같은 파이프라인/학습 그룹 (분산 시 통신 비용 발생)
    comm_mib: float = 0.0        # 그룹 내 다른 노드 작업과 주고받는 데이터량


@dataclass
class Node:
    name: str
    mem_mib: int
    slots: int = 8               # 동시 작업 수 상한
    cost_per_compute: float = 1.0  # 노드 종류별 실행 비용 (느린 가속기 = 큰 값)


@dataclass
class Placement:
    assignment: Dict[str, str]
    cost: float
    exec_cost: float
    comm_cost: float
    nodes_explored: int
    optimal: bool


def _comm_cost(jobs: Sequence[Job], assign: Dict[str, str], comm_rate: float) -> float:
    """같은 그룹인데 노드가 다른 작업 쌍마다 min(comm)×rate."""
    total = 0.0
    by_group: Dict[str, List[Job]] = {}
    for j in jobs:
        if j.group:
            by_group.setdefault(j.group, []).append(j)
    for g, js in by_group.items():
        for i in range(len(js)):
            for k in range(i + 1, len(js)):
                a, b = js[i], js[k]
                if a.name in assign and b.name in assign and assign[a.name] != assign[b.name]:
                    total += min(a.comm_mib, b.comm_mib) * comm_rate
    return total


def _exec_cost(job: Job, node: Node) -> float:
    return job.compute * node.cost_per_compute


def _ffd(jobs: Sequence[Job], nodes: Sequence[Node]) -> Optional[Dict[str, str]]:
    """초기 상계: 메모리 큰 작업부터, 같은 그룹을 가능하면 같은 노드에."""
    assign: Dict[str, str] = {}
    mem = {n.name: n.mem_mib for n in nodes}
    cnt = {n.name: 0 for n in nodes}
    by_name = {n.name: n for n in nodes}
    group_node: Dict[str, str] = {}
    for j in sorted(jobs, key=lambda x: -x.mem_mib):
        order = sorted(nodes, key=lambda n: _exec_cost(j, n))
        if j.group in group_node:
            order = [by_name[group_node[j.group]]] + [n for n in order if n.name != group_node[j.group]]
        for n in order:
            if mem[n.name] >= j.mem_mib and cnt[n.name] < n.slots:
                assign[j.name] = n.name
                mem[n.name] -= j.mem_mib
                cnt[n.name] += 1
                if j.group:
                    group_node.setdefault(j.group, n.name)
                break
        else:
            return None
    return assign


def solve_placement(jobs: Sequence[Job], nodes: Sequence[Node], comm_rate: float = 0.01, max_nodes: int = 200000) -> Placement:
    """분기 한정법으로 최소 비용 배치. max_nodes 탐색 후에는 현재 최선해를 근사해로 돌려준다."""
    jobs = sorted(jobs, key=lambda j: (-j.mem_mib, j.name))   # 큰 작업 먼저 분기 → 빠른 가지치기
    best = _ffd(jobs, nodes)
    best_cost = float("inf")
    if best is not None:
        best_cost = sum(_exec_cost(j, next(n for n in nodes if n.name == best[j.name])) for j in jobs) + _comm_cost(jobs, best, comm_rate)
    min_exec = {j.name: min(_exec_cost(j, n) for n in nodes) for j in jobs}
    explored = 0
    optimal = True

    assign: Dict[str, str] = {}
    mem = {n.name: n.mem_mib for n in nodes}
    cnt = {n.name: 0 for n in nodes}

    def lower_bound(i: int, cur_exec: float) -> float:
        rest = sum(min_exec[j.name] for j in jobs[i:])
        return cur_exec + rest + _comm_cost(jobs, assign, comm_rate)   # 이미 확정된 쌍의 통신 비용은 하한에 포함

    def rec(i: int, cur_exec: float) -> None:
        nonlocal best, best_cost, explored, optimal
        explored += 1
        if explored > max_nodes:
            optimal = False
            return
        if i == len(jobs):
            total = cur_exec + _comm_cost(jobs, assign, comm_rate)
            if total < best_cost - 1e-9:
                best_cost, best = total, dict(assign)
            return
        if lower_bound(i, cur_exec) >= best_cost - 1e-9:
            return
        j = jobs[i]
        for n in sorted(nodes, key=lambda n: _exec_cost(j, n)):
            if mem[n.name] < j.mem_mib or cnt[n.name] >= n.slots:
                continue
            assign[j.name] = n.name
            mem[n.name] -= j.mem_mib
            cnt[n.name] += 1
            rec(i + 1, cur_exec + _exec_cost(j, n))
            cnt[n.name] -= 1
            mem[n.name] += j.mem_mib
            del assign[j.name]

    rec(0, 0.0)
    if best is None:
        raise ValueError("infeasible: jobs do not fit the nodes")
    by_name = {n.name: n for n in nodes}
    ex = sum(_exec_cost(j, by_name[best[j.name]]) for j in jobs)
    cm = _comm_cost(jobs, best, comm_rate)
    return Placement(dict(best), round(ex + cm, 6), round(ex, 6), round(cm, 6), explored, optimal)
