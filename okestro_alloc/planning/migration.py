# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""이기종 AI반도체 간 인스턴스 마이그레이션 및 노드 유지보수 대피 계획 수립 모듈.

노드 유지보수·장애 시 그 노드의 인스턴스(학습·추론 작업)를 다른 노드로 옮기는 계획을 세운다. 인스턴스마다
실행 가능한 가속기 종류(예: GPU 전용, GPU·NPU 모두 가능)와 필요 자원이 있고, 노드마다 가속기 종류·여유 용량·
네트워크 근접성이 있다. 계획은 (1) 옮기지 못하는 인스턴스를 최소화하고 (2) 같은 종류 가속기로의 이동을 우선하며
(3) 네트워크 근접 노드를 선호하고 (4) 긴급·무중단 인스턴스를 먼저 옮기는 순서로 단계를 만든다. 재균형
(plan_rebalance)은 과부하 노드에서 유휴 노드로 인스턴스를 옮겨 노드 간 가속기 사용률 편차를 줄인다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass
class Instance:
    name: str
    node: str
    accel_kind: str                  # 현재 실행 중인 가속기 종류
    accel: int                       # 필요 가속기 수
    mem_mib: int
    compatible: Sequence[str] = ()   # 실행 가능한 가속기 종류 (빈 값이면 현재 종류만)
    priority: int = 1                # 작을수록 먼저 옮김
    live_capable: bool = True        # 무중단(라이브) 마이그레이션 가능 여부


@dataclass
class NodeCapacity:
    name: str
    accel_kind: str
    accel_free: int
    mem_free_mib: int
    zone: str = "default"            # 같은 zone = 네트워크 근접
    maintenance: bool = False


@dataclass
class MigrationStep:
    instance: str
    src: str
    dst: str
    mode: str                        # live | cold
    kind_change: bool
    reason: str


@dataclass
class MigrationPlan:
    steps: List[MigrationStep] = field(default_factory=list)
    stranded: List[str] = field(default_factory=list)   # 옮기지 못한 인스턴스
    downtime_instances: int = 0

    def summary(self) -> Dict[str, object]:
        return {"moves": len(self.steps), "live": sum(1 for s in self.steps if s.mode == "live"),
                "cold": sum(1 for s in self.steps if s.mode == "cold"), "kind_changes": sum(1 for s in self.steps if s.kind_change),
                "stranded": list(self.stranded)}


def _candidates(inst: Instance, nodes: Dict[str, NodeCapacity], src_zone: str) -> List[Tuple[int, int, str]]:
    kinds = set(inst.compatible) | {inst.accel_kind}
    out = []
    for n in nodes.values():
        if n.maintenance or n.name == inst.node or n.accel_kind not in kinds:
            continue
        if n.accel_free < inst.accel or n.mem_free_mib < inst.mem_mib:
            continue
        same_kind = 0 if n.accel_kind == inst.accel_kind else 1
        near = 0 if n.zone == src_zone else 1
        out.append((same_kind, near, n.name))
    return sorted(out)


def plan_evacuation(instances: Sequence[Instance], nodes: Sequence[NodeCapacity], evacuate: str) -> MigrationPlan:
    """노드 evacuate 의 인스턴스를 전부 옮기는 계획. 우선순위 → 큰 인스턴스 순으로 배치한다."""
    caps = {n.name: NodeCapacity(**vars(n)) for n in nodes}
    if evacuate in caps:
        caps[evacuate].maintenance = True
    src_zone = caps[evacuate].zone if evacuate in caps else "default"
    plan = MigrationPlan()
    targets = sorted((i for i in instances if i.node == evacuate), key=lambda i: (i.priority, -i.accel, -i.mem_mib))
    for inst in targets:
        cands = _candidates(inst, caps, src_zone)
        if not cands:
            plan.stranded.append(inst.name)
            continue
        same_kind, near, dst = cands[0]
        caps[dst].accel_free -= inst.accel
        caps[dst].mem_free_mib -= inst.mem_mib
        kind_change = same_kind == 1
        mode = "live" if inst.live_capable and not kind_change else "cold"
        if mode == "cold":
            plan.downtime_instances += 1
        reason = ("same accelerator" if not kind_change else f"accelerator change -> {caps[dst].accel_kind}") + (", same zone" if near == 0 else ", remote zone")
        plan.steps.append(MigrationStep(inst.name, evacuate, dst, mode, kind_change, reason))
    return plan


def plan_rebalance(instances: Sequence[Instance], nodes: Sequence[NodeCapacity], accel_total: Dict[str, int],
                   target_spread: float = 0.2, max_moves: int = 10) -> MigrationPlan:
    """가속기 사용률 편차가 target_spread 를 넘으면 최대 사용 노드에서 최소 사용 노드로 옮긴다."""
    caps = {n.name: NodeCapacity(**vars(n)) for n in nodes}
    plan = MigrationPlan()
    by_node: Dict[str, List[Instance]] = {}
    for i in instances:                                   # 입력 인스턴스는 바꾸지 않는다 (복사본에서 위치를 갱신)
        by_node.setdefault(i.node, []).append(Instance(**vars(i)))

    def util(n: str) -> float:
        t = accel_total.get(n, 0)
        return (t - caps[n].accel_free) / t if t else 0.0

    for _ in range(max_moves):
        active = [n for n in caps if accel_total.get(n, 0) > 0 and not caps[n].maintenance]
        if len(active) < 2:
            break
        hi = max(active, key=util)
        lo = min(active, key=util)
        if util(hi) - util(lo) <= target_spread:
            break
        movable = sorted((i for i in by_node.get(hi, []) if i.live_capable and caps[lo].accel_kind in (set(i.compatible) | {i.accel_kind})
                          and caps[lo].accel_free >= i.accel and caps[lo].mem_free_mib >= i.mem_mib), key=lambda i: i.accel)
        if not movable:
            break
        inst = movable[0]
        before = f"rebalance {util(hi):.0%} vs {util(lo):.0%}"     # 이동 전 사용률 (이동을 결정한 근거)
        caps[hi].accel_free += inst.accel
        caps[hi].mem_free_mib += inst.mem_mib
        caps[lo].accel_free -= inst.accel
        caps[lo].mem_free_mib -= inst.mem_mib
        by_node[hi].remove(inst)
        by_node.setdefault(lo, []).append(inst)
        inst.node = lo
        plan.steps.append(MigrationStep(inst.name, hi, lo, "live", caps[lo].accel_kind != inst.accel_kind, before))
    return plan
