# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""활용률 최대화 알고리즘 (가중 스코어링).

대기열 순서대로 작업을 하나씩 본다. 배치할 수 있는 노드마다 "이 작업을 놓은 뒤의 사용률"을
AI반도체·CPU·메모리 가중합으로 점수화하고, 점수가 가장 높은(가장 꽉 차는) 노드에 놓는다.
이미 쓰이는 노드부터 채워 빈 노드를 남기므로 클러스터의 자원 조각화가 줄어든다.
"""
from ..model import Plan

KEY = "util"
NAME = "활용률 최대화 (가중 스코어링)"
SCHEDULER = "okestro-util"
SUMMARY = "배치 후 AI반도체·CPU·메모리 사용률의 가중합이 가장 높은 노드에 작업을 놓는다"


def score(state, pod, node, w):
    u = state.util(node, pod.req)
    return 100.0 * (w["accelerator"] * u["accelerator"] + w["cpu"] * u["cpu"] + w["memory"] * u["memory"])


def schedule(state, pods, cfg):
    plan, w = Plan(), cfg["weights"]
    plan.meta = {"weights": w}
    for pod in sorted(pods, key=lambda p: p.queue_key):
        cands, why = [], []
        for n in state.nodes:
            ok, r = state.feasible(pod, n)
            if ok:
                cands.append(n)
            else:
                why.append(f"{n.name}: {r}")
        if not cands:
            plan.pending.append((pod, "배치할 수 있는 노드 없음 (" + "; ".join(why) + ")"))
            continue
        scores = {n.name: round(score(state, pod, n, w), 2) for n in cands}
        best = max(cands, key=lambda n: scores[n.name])      # 동점이면 이름이 앞선 노드 (cands는 이름순)
        state.place(pod, best)
        plan.binds.append((pod, best.name, {"rule": "최고 점수 노드", "score": scores[best.name], "scores": scores}))
    return plan
