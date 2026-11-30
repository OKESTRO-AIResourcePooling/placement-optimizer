# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""오케스트로 자원할당 스케줄러 본체.

Kubernetes 다중 스케줄러 방식으로 동작한다. 파드의 spec.schedulerName 이
okestro-util / okestro-milp / okestro-priority 이면 해당 알고리즘으로 노드를 정해 Binding API로 배치한다.
지원 알고리즘 목록은 ConfigMap okestro-system/okestro-allocator 에 등록한다.

  python3 -m okestro_alloc.allocator            계속 실행 (Ctrl+C 또는 SIGTERM으로 종료)
  python3 -m okestro_alloc.allocator --once     대기 중인 파드를 한 번만 처리
"""
import argparse
import datetime
import json
import os
import platform
import signal
import sys
import time

from . import COMPONENT, PREFIX, REGISTRY_CM, SYSTEM_NS, VERSION, kube
from .algorithms import ALGORITHMS, registry, warmup
from .model import ROOT, Snapshot, State, load_config

BUNDLE_WAIT = float(os.environ.get("ALLOC_BUNDLE_WAIT", "15"))     # 묶음이 다 모이기를 기다리는 최대 시간(초)
EVICT_WAIT = float(os.environ.get("ALLOC_EVICT_WAIT", "120"))      # 선점한 작업이 노드에서 내려가기를 기다리는 최대 시간(초)
HEARTBEAT = 5.0


def log(*a):
    print(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], *a, flush=True)


def iso_ms():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def age_seconds(created):
    try:
        t = datetime.datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
        return (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds()
    except ValueError:
        return 0.0


class Allocator:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cycle_no = 0
        self.last_reason = {}          # 파드 uid → 마지막으로 남긴 대기 사유
        self.last_beat = 0.0
        self.host = platform.node().split(".")[0]
        self.started = kube.now_iso()
        self.decisions = os.path.join(os.environ.get("ALLOC_LOG_DIR") or os.path.join(ROOT, "logs"), "decisions.jsonl")
        os.makedirs(os.path.dirname(self.decisions), exist_ok=True)

    # ---------------------------------------------------------------- 등록·생존 신호
    def register(self):
        t0 = time.perf_counter()
        self.solvers = warmup()
        for k, v in self.solvers.items():
            log(f"[준비] {k}: {v} ({time.perf_counter() - t0:.1f}초)")
        kube.apply([
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": SYSTEM_NS}},
            {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": REGISTRY_CM, "namespace": SYSTEM_NS, "labels": {"app.kubernetes.io/name": COMPONENT}},
             "data": {"component": COMPONENT, "version": VERSION, "state": "running", "host": self.host, "pid": str(os.getpid()),
                      "started": self.started, "heartbeat": kube.now_iso(),
                      "algorithms": json.dumps(registry(self.solvers), ensure_ascii=False)}},
        ])
        log(f"[등록] {COMPONENT} v{VERSION} · 알고리즘 {len(ALGORITHMS)}종: " + ", ".join(f"{a.KEY}({a.SCHEDULER})" for a in ALGORITHMS))

    def beat(self, state="running", force=False):
        if not force and time.time() - self.last_beat < HEARTBEAT:
            return
        self.last_beat = time.time()
        kube.patch("configmap", REGISTRY_CM, {"data": {"heartbeat": kube.now_iso(), "state": state}}, SYSTEM_NS, check=False)

    # ---------------------------------------------------------------- 한 주기
    def ready(self, snap, mine):
        """묶음(bundle)으로 제출된 작업은 묶음이 다 모인 뒤에 한꺼번에 본다."""
        out, groups = [], {}
        for p in mine:
            groups.setdefault((p.ns, p.bundle), []).append(p)
        for (ns, b), ps in groups.items():
            size = max(p.bundle_size for p in ps)
            if not b or size <= 0:
                out += ps
                continue
            have = sum(1 for q in snap.pods if q.ns == ns and q.bundle == b and not q.deleting and q.phase not in ("Succeeded", "Failed"))
            if have >= size or max(age_seconds(p.created) for p in ps) > BUNDLE_WAIT:
                out += ps
        return out

    def cycle(self):
        snap = Snapshot.load(self.cfg)
        names = {a.SCHEDULER for a in ALGORITHMS}
        pend = [p for p in snap.pods if p.scheduler in names and not p.node and not p.deleting and p.phase == "Pending"]
        if not pend:
            return 0
        done = 0
        for algo in ALGORITHMS:
            mine = self.ready(snap, [p for p in pend if p.scheduler == algo.SCHEDULER])
            if not mine:
                continue
            self.cycle_no += 1
            state = State(snap)
            t0 = time.perf_counter()
            plan = algo.schedule(state, mine, self.cfg)
            ms = round((time.perf_counter() - t0) * 1000, 3)
            n = self.execute(algo, plan, ms)
            done += n
            if n:
                snap = Snapshot.load(self.cfg)
        return done

    def execute(self, algo, plan, ms):
        acted = 0
        # 1) 선점: 낮은 우선순위 작업을 내보내고, 노드에서 완전히 내려갈 때까지 기다린다
        for victim, by, why in plan.preempts:
            kube.patch("pod", victim.name, {"metadata": {"annotations": {PREFIX + "preempted-by": by.name, PREFIX + "preempted-at": iso_ms()}}}, victim.ns, check=False)
            kube.event(victim.obj, "Preempted", f"우선순위가 높은 작업 {by.job}(우선순위 {by.priority})에 자원을 내주도록 선점됨 ({why})", "Warning")
            kube.delete("pod", victim.name, victim.ns, grace=1)
            log(f"[선점] {algo.KEY}: {victim.key}(우선순위 {victim.priority}, {victim.node}) ← {by.key}(우선순위 {by.priority})")
            self.record({"type": "preempt", "algorithm": algo.KEY, "victim": victim.key, "victim_job": victim.job, "victim_priority": victim.priority,
                         "node": victim.node, "by": by.key, "by_job": by.job, "by_priority": by.priority})
            acted += 1
        if plan.preempts:
            t0 = time.time()
            left = {v.key: v for v, _, _ in plan.preempts}
            while left and time.time() - t0 < EVICT_WAIT:
                for k, v in list(left.items()):
                    if kube.get_or_none(["pod", v.name, "-n", v.ns]) is None:
                        left.pop(k)
                if left:
                    time.sleep(0.3)
            if left:
                log(f"[경고] 선점한 작업이 아직 노드에 남아 있음: {', '.join(left)} (이번 주기의 배치를 미룬다)")
                return acted
        # 2) 배치
        for pod, node, info in plan.binds:
            decision = {"allocator": f"{COMPONENT}/{VERSION}", "algorithm": algo.KEY, "scheduler": algo.SCHEDULER, "node": node,
                        "cycle": self.cycle_no, "compute_ms": ms, "time": iso_ms()}
            decision.update(info)
            decision.update({k: v for k, v in plan.meta.items() if k in ("solver", "status", "solve_ms", "loads", "weights", "variables")})
            try:
                kube.patch("pod", pod.name, {"metadata": {"annotations": {PREFIX + "algorithm": algo.KEY, PREFIX + "decision": json.dumps(decision, ensure_ascii=False)}}}, pod.ns)
                kube.bind(pod.ns, pod.name, node)
            except kube.KubeError as e:
                log(f"[오류] {pod.key} 배치 실패: {e}")
                continue
            kube.event(pod.obj, "Scheduled", f"{algo.NAME} 알고리즘으로 {node}에 배치 ({info.get('rule', '')})")
            self.last_reason.pop(pod.uid, None)
            log(f"[배치] {algo.KEY}: {pod.key} → {node}  {json.dumps({k: v for k, v in info.items() if k != 'scores'}, ensure_ascii=False)}")
            self.record({"type": "bind", "pod": pod.key, "job": pod.job, **decision})
            acted += 1
        # 3) 대기: 사유가 바뀌었을 때만 남긴다
        for pod, why in plan.pending:
            if self.last_reason.get(pod.uid) == why:
                continue
            self.last_reason[pod.uid] = why
            kube.patch("pod", pod.name, {"metadata": {"annotations": {PREFIX + "algorithm": algo.KEY, PREFIX + "pending-reason": why}}}, pod.ns, check=False)
            kube.event(pod.obj, "FailedScheduling", f"{algo.NAME}: {why}", "Warning")
            log(f"[대기] {algo.KEY}: {pod.key}: {why}")
            self.record({"type": "pending", "algorithm": algo.KEY, "pod": pod.key, "job": pod.job, "reason": why})
        return acted

    def record(self, d):
        d = {"t": iso_ms(), **d}
        with open(self.decisions, "a", encoding="utf-8") as f:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")


def main():
    ap = argparse.ArgumentParser(description="오케스트로 자원할당 스케줄러")
    ap.add_argument("--poll", type=float, default=float(os.environ.get("ALLOC_POLL", "0.5")), help="대기 파드 확인 주기(초)")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    al = Allocator(load_config())
    al.register()
    stop = {"flag": False}

    def on_signal(*_):
        stop["flag"] = True
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    log(f"[시작] 대기 파드 확인 주기 {args.poll}초 · kubectl {kube.KUBECTL} · KUBECONFIG {os.environ.get('KUBECONFIG', '(기본)')}")
    while not stop["flag"]:
        try:
            al.cycle()
            al.beat()
        except kube.KubeError as e:
            log(f"[오류] {e}")
            time.sleep(2)
        except Exception as e:      # 한 주기의 오류로 스케줄러가 멈추지 않게 한다
            log(f"[오류] {type(e).__name__}: {e}")
            time.sleep(2)
        if args.once:
            break
        time.sleep(args.poll)
    try:
        al.beat("stopped", force=True)
    except Exception:
        pass
    log("[종료]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
