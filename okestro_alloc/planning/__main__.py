# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""배치 계획 명령행 도구: JSON 입력 → 계획(JSON 또는 표).

  python3 -m okestro_alloc.planning place     examples/place.json
  python3 -m okestro_alloc.planning evacuate  examples/evacuate.json [--node n1]
  python3 -m okestro_alloc.planning rebalance examples/rebalance.json --text

입력 파일 대신 '-' 를 주면 표준 입력에서 읽는다.
"""
import argparse
import json
import sys
from dataclasses import asdict

from .migration import Instance, NodeCapacity, plan_evacuation, plan_rebalance
from .milp_placement import Job, Node, solve_placement


def _load(path):
    if path == "-":
        return json.load(sys.stdin)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _build(cls, rows, what):
    out = []
    for i, r in enumerate(rows):
        try:
            out.append(cls(**{k: (tuple(v) if k == "compatible" else v) for k, v in r.items()}))
        except TypeError as e:
            raise ValueError(f"{what}[{i}]: {e}") from None
    return out


def place(doc):
    p = solve_placement(_build(Job, doc["jobs"], "jobs"), _build(Node, doc["nodes"], "nodes"),
                        comm_rate=float(doc.get("comm_rate", 0.01)), max_nodes=int(doc.get("max_nodes", 200000)))
    return asdict(p)


def evacuate(doc, node=None):
    target = node or doc.get("evacuate")
    if not target:
        raise ValueError("대피할 노드가 없습니다 (입력의 evacuate 또는 --node)")
    instances = _build(Instance, doc["instances"], "instances")
    nodes = _build(NodeCapacity, doc["nodes"], "nodes")
    known = {n.name for n in nodes} | {i.node for i in instances}      # 용량 정보 없이 인스턴스만 있는 노드도 대피할 수 있다
    if target not in known:
        raise ValueError(f"대피할 노드 {target!r} 이(가) 입력에 없음 (입력의 노드: {', '.join(sorted(known)) or '없음'})")
    if not any(i.node == target for i in instances):
        print(f"안내: 노드 {target!r} 에 옮길 인스턴스가 없음", file=sys.stderr)
    plan = plan_evacuation(instances, nodes, target)
    return {"evacuate": target, "steps": [asdict(s) for s in plan.steps], "stranded": plan.stranded,
            "downtime_instances": plan.downtime_instances, "summary": plan.summary()}


def rebalance(doc):
    plan = plan_rebalance(_build(Instance, doc["instances"], "instances"), _build(NodeCapacity, doc["nodes"], "nodes"),
                          {k: int(v) for k, v in doc["accel_total"].items()}, target_spread=float(doc.get("target_spread", 0.2)),
                          max_moves=int(doc.get("max_moves", 10)))
    return {"steps": [asdict(s) for s in plan.steps], "summary": plan.summary()}


def as_text(cmd, r):
    if cmd == "place":
        lines = [f"총비용 {r['cost']:g} = 실행 {r['exec_cost']:g} + 통신 {r['comm_cost']:g} · 탐색 {r['nodes_explored']} · {'최적' if r['optimal'] else '근사(탐색 상한)'}"]
        width = max(len(j) for j in r["assignment"]) if r["assignment"] else 0
        lines += [f"  {j.ljust(width)} -> {n}" for j, n in sorted(r["assignment"].items())]
        return "\n".join(lines)
    lines = [f"  {s['instance']}: {s['src']} -> {s['dst']} ({s['mode']}{', 종류 변경' if s['kind_change'] else ''}) {s['reason']}" for s in r["steps"]]
    s = r["summary"]
    head = f"이동 {s['moves']}건 (라이브 {s['live']}, 중단 {s['cold']}, 종류 변경 {s['kind_changes']})"
    if s["stranded"]:
        head += f" · 옮기지 못함: {', '.join(s['stranded'])}"
    return "\n".join([head] + lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m okestro_alloc.planning", description="LLM 작업 배치·대피·재균형 계획")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("place", "evacuate", "rebalance"):
        sp = sub.add_parser(name)
        sp.add_argument("input", help="입력 JSON 파일 ('-' 는 표준 입력)")
        sp.add_argument("--text", action="store_true", help="JSON 대신 읽기 쉬운 표로 출력")
        if name == "evacuate":
            sp.add_argument("--node", help="대피할 노드 (입력의 evacuate 보다 우선)")
    args = ap.parse_args(argv)
    try:
        doc = _load(args.input)
        r = place(doc) if args.cmd == "place" else evacuate(doc, args.node) if args.cmd == "evacuate" else rebalance(doc)
    except (KeyError, ValueError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 2
    print(as_text(args.cmd, r) if args.text else json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
