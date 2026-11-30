# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""우선순위 기반 선점 알고리즘.

우선순위가 높은 작업부터 본다. 빈 자원이 있으면 가장 여유 있는 노드에 놓고,
없으면 그 작업보다 우선순위가 낮은 실행 중 작업을 골라 내보낸(선점) 뒤 그 자리에 놓는다.
선점 대상은 우선순위가 가장 낮은 작업, 같으면 가장 나중에 제출된 작업부터 고른다.
"""
from ..model import Plan

KEY = "priority"
NAME = "우선순위 기반 선점"
SCHEDULER = "okestro-priority"
SUMMARY = "우선순위가 높은 작업부터 놓고, 자원이 모자라면 우선순위가 낮은 작업을 선점한다"


def _spread_key(state, pod, node):
    u = state.util(node, pod.req)
    return (round(u["accelerator"], 6), round((u["cpu"] + u["memory"]) / 2, 6), node.name)   # 낮을수록 여유 있음


def _victims(state, pod, node, managed):
    """node에서 pod를 놓기 위해 내보낼 작업 목록 (없으면 None)."""
    cands = [v for v in state.on_node[node.name] if v.priority < pod.priority and managed(v)]
    cands.sort(key=lambda v: (v.priority, -(v.order or 0), v.name))
    need = {k: v - state.free[node.name].get(k, 0) for k, v in pod.req.items()}
    need = {k: v for k, v in need.items() if v > 0}
    chosen = []
    for v in cands:
        if not need:
            break
        if not any(v.req.get(k, 0) > 0 for k in need):
            continue          # 모자란 자원을 내주지 못하는 작업은 건드리지 않는다
        chosen.append(v)
        need = {k: n - v.req.get(k, 0) for k, n in need.items()}
        need = {k: n for k, n in need.items() if n > 0}
    return chosen if not need else None


def schedule(state, pods, cfg):
    plan = Plan()
    managed = lambda v: v.scheduler.startswith("okestro-")      # 이 스케줄러가 배치한 작업만 선점한다
    order = sorted(pods, key=lambda p: (-p.priority,) + p.queue_key)
    for rank, pod in enumerate(order, 1):
        static = [n for n in state.nodes if state.static_ok(pod, n)[0]]
        cands = [n for n in static if state.fits(pod, n)[0]]
        if cands:
            best = min(cands, key=lambda n: _spread_key(state, pod, n))
            state.place(pod, best)
            plan.binds.append((pod, best.name, {"rule": "여유 자원이 가장 많은 노드", "priority": pod.priority, "rank": rank}))
            continue
        best = None
        for n in static:
            vs = _victims(state, pod, n, managed)
            if vs is None:
                continue
            cost = (max(v.priority for v in vs), len(vs), n.name)
            if best is None or cost < best[0]:
                best = (cost, n, vs)
        if best is None:
            plan.pending.append((pod, f"자원 부족, 선점할 수 있는 더 낮은 우선순위 작업 없음 (우선순위 {pod.priority})"))
            continue
        _, node, vs = best
        for v in vs:
            state.remove(v)
            plan.preempts.append((v, pod, f"우선순위 {v.priority} < {pod.priority}"))
        state.place(pod, node)
        plan.binds.append((pod, node.name, {"rule": "낮은 우선순위 작업 선점", "priority": pod.priority, "rank": rank,
                                            "preempted": [{"job": v.job, "pod": v.name, "priority": v.priority} for v in vs]}))
    return plan
