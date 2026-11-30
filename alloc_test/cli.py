# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""시험항목 4 시험 도구 명령: prepare / check / algos / run / report / clean."""
import argparse
import datetime
import json
import os
import sys
import time

from okestro_alloc import PREFIX, REGISTRY_CM, SYSTEM_NS, kube
from okestro_alloc.model import Pod, Snapshot, State, load_config, quantity

from . import VERSION
from .tables import kv, rule, table

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.environ.get("ALLOC_RESULTS") or os.path.join(ROOT, "results")
ORDER = ["util", "milp", "priority"]
SHORT = {"util": "활용률 최대화", "milp": "MILP 배치 최적화", "priority": "우선순위 선점"}
KIND_LABEL = {"학습": "train", "추론": "infer", "혼합": "hybrid"}
CRITERION = 1                                                   # 판정기준: 1종 이상
TIMEOUT = float(os.environ.get("ALLOC_TIMEOUT", "180"))         # 배치·실행 대기 한도(초)
BEAT_LIMIT = 20                                                 # 스케줄러 생존 신호 허용 지연(초)


def out(*a):
    print(*a, flush=True)


def gib(b):
    v = b / 2**30
    return f"{v:.0f} GiB" if abs(v - round(v)) < 0.05 else f"{v:.1f} GiB"


def cores(m):
    v = m / 1000
    return f"{v:.0f}" if abs(v - round(v)) < 0.005 else f"{v:.1f}"


def load_bundle():
    with open(os.environ.get("ALLOC_BUNDLE") or os.path.join(ROOT, "conf", "bundle.json"), encoding="utf-8") as f:
        return json.load(f)


def save(name, data):
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, name), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def load(name):
    p = os.path.join(RESULTS, name)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def accel_text(node):
    return ", ".join(f"{a['kind']} {a['product']} ×{a['count']}" for a in node.accels) or "-"


SIM_NOTE = "KWOK 가짜 노드 (리허설용 클러스터). 정식 시험은 실제 AI반도체 서버 클러스터에서 수행"


def node_json(n):
    return {"name": n.name, "control_plane": n.control_plane, "ready": n.ready, "simulated": n.simulated, "cpu": n.alloc.get("cpu", 0) / 1000, "memory_gib": round(n.alloc.get("memory", 0) / 2**30, 1),
            "accels": n.accels, "os": n.info.get("osImage", ""), "kubelet": n.info.get("kubeletVersion", "")}


# ---------------------------------------------------------------- 제어 평면(스케줄러) 등록 정보
def registry():
    """클러스터의 ConfigMap에서 스케줄러 등록 정보를 읽는다. (정보 dict 또는 None)"""
    cm = kube.get_or_none(["configmap", REGISTRY_CM, "-n", SYSTEM_NS])
    if not cm:
        return None
    d = cm.get("data", {})
    try:
        algos = json.loads(d.get("algorithms", "[]"))
    except ValueError:
        algos = []
    age = None
    try:
        t = datetime.datetime.strptime(d.get("heartbeat", ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
        age = (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds()
    except ValueError:
        pass
    alive = d.get("state") == "running" and age is not None and age <= BEAT_LIMIT
    return {"component": d.get("component", ""), "version": d.get("version", ""), "state": d.get("state", ""), "host": d.get("host", ""),
            "started": d.get("started", ""), "heartbeat": d.get("heartbeat", ""), "age": age, "alive": alive, "algorithms": algos}


def allocator_text(reg):
    if not reg:
        return "등록 정보 없음 (스케줄러가 시작되지 않음)"
    if not reg["alive"]:
        return f"응답 없음 ({reg['component']} v{reg['version']}, 상태 {reg['state'] or '?'}, 마지막 신호 {reg['heartbeat'] or '없음'})"
    return f"실행 중 ({reg['component']} v{reg['version']}, 실행 위치 {reg['host']}, 마지막 신호 {max(0, reg['age']):.0f}초 전)"


# ---------------------------------------------------------------- 작업 매니페스트
def job_manifest(j, bundle, scheduler, algo, run_id, order, bundle_size):
    ann = {PREFIX + "order": str(order), PREFIX + "size": str(j.get("size", 1))}
    if bundle_size:
        ann[PREFIX + "bundle-size"] = str(bundle_size)
    if j.get("gpuMemGiB"):
        ann[PREFIX + "gpu-mem-gib"] = str(j["gpuMemGiB"])
    if j.get("commGroup"):
        ann[PREFIX + "comm-group"] = j["commGroup"]
        ann[PREFIX + "comm-cost"] = str(j.get("commCost", 1))
    labels = {PREFIX + "bundle": run_id, PREFIX + "job": j["name"], PREFIX + "kind": KIND_LABEL.get(j["kind"], "job"), PREFIX + "algorithm": algo}
    res = {"cpu": str(j["cpu"]), "memory": str(j["memory"])}
    res.update({k: str(v) for k, v in j.get("accel", {}).items()})
    return {"apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": j["name"], "namespace": bundle["namespace"], "labels": labels},
            "spec": {"backoffLimit": 20, "template": {
                "metadata": {"labels": labels, "annotations": ann},
                "spec": {"schedulerName": scheduler, "priorityClassName": j["priorityClass"], "restartPolicy": "Never", "terminationGracePeriodSeconds": 1,
                         "containers": [{"name": "workload", "image": bundle["image"], "resources": {"limits": res, "requests": res}}]}}}}


def as_pod(j, bundle, cfg):
    """작업 정의를 스케줄러가 보는 파드 모양으로 바꾼다 (사전 점검용)."""
    m = job_manifest(j, bundle, "check", "check", "check", 1, 0)
    t = m["spec"]["template"]
    obj = {"metadata": {"name": j["name"], "namespace": bundle["namespace"], "labels": t["metadata"]["labels"], "annotations": t["metadata"]["annotations"]},
           "spec": dict(t["spec"], priority=bundle["priorityClasses"].get(j["priorityClass"], 0)), "status": {"phase": "Pending"}}
    return Pod(obj, cfg)


def bundle_rows(bundle, extra=True):
    rows = []
    js = bundle["jobs"] + ([dict(bundle["extra"], _extra=True)] if extra and bundle.get("extra") else [])
    for j in js:
        acc = ", ".join(f"{k} ×{v}" for k, v in j.get("accel", {}).items())
        rows.append([j["name"] + (" (추가)" if j.get("_extra") else ""), j["kind"], f"{bundle['priorityClasses'].get(j['priorityClass'], 0)} ({j['priorityClass']})",
                     j["cpu"], j["memory"], acc, f"{j['gpuMemGiB']} GiB" if j.get("gpuMemGiB") else "-", j.get("size", 1), j.get("commGroup", "-")])
    return rows


# ---------------------------------------------------------------- prepare / clean
def prepare(_args):
    b = load_bundle()
    objs = [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": b["namespace"]}}]
    for name, val in b["priorityClasses"].items():
        objs.append({"apiVersion": "scheduling.k8s.io/v1", "kind": "PriorityClass", "metadata": {"name": name}, "value": val, "globalDefault": False,
                     "description": "시험항목 4 자원할당 알고리즘 시험용 우선순위"})
    out(kube.apply(objs))
    out(f"[prepare] 시험 네임스페이스 {b['namespace']}, 우선순위 클래스 {len(b['priorityClasses'])}개 준비 완료")
    return 0


def cleanup_jobs(ns, quiet=False):
    """시험 네임스페이스의 작업과 파드를 모두 지우고, 사라질 때까지 기다린다."""
    kube.run(["delete", "jobs", "--all", "-n", ns, "--wait=false", "--ignore-not-found"], check=False, timeout=120)
    t0 = time.time()
    while time.time() - t0 < 120:
        if not kube.get(["jobs", "-n", ns])["items"] and not kube.pods(ns):
            break
        if time.time() - t0 > 5:      # 남은 파드는 직접 지운다
            kube.run(["delete", "pods", "--all", "-n", ns, "--wait=false", "--grace-period=1", "--ignore-not-found"], check=False, timeout=120)
        time.sleep(0.4)
    else:
        raise kube.KubeError(f"{ns} 네임스페이스의 이전 작업이 지워지지 않았습니다")
    kube.run(["delete", "events", "--all", "-n", ns], check=False, timeout=60)
    if not quiet:
        out(kv("이전 시험 작업 정리", f"{ns} 네임스페이스의 작업·파드 삭제 완료"))


def clean(_args):
    b = load_bundle()
    if kube.get_or_none(["namespace", b["namespace"]]):
        cleanup_jobs(b["namespace"], quiet=True)
        out(f"{b['namespace']} 네임스페이스의 시험 작업 삭제 완료")
    n = 0
    if os.path.isdir(RESULTS):
        for f in os.listdir(RESULTS):
            if f.endswith(".json"):
                os.remove(os.path.join(RESULTS, f))
                n += 1
    out(f"results/ 결과 파일 {n}개 삭제 완료")
    return 0


# ---------------------------------------------------------------- check
def check(_args):
    cfg, b = load_config(), load_bundle()
    out(rule(f"[환경 확인] Kubernetes 클러스터 · AI반도체 · 시험용 작업 묶음  (alloc-algo-test v{VERSION})"))
    sv, cv = kube.versions()
    snap = Snapshot.load(cfg)
    nodes = [snap.nodes[k] for k in sorted(snap.nodes)]
    out(kv("Kubernetes", f"서버 {sv or '?'} / kubectl {cv or '?'}"))
    sim = any(n.simulated for n in nodes)
    if sim:
        out(kv("노드 종류", SIM_NOTE))
    out("")
    out("  ▶ 클러스터 노드와 AI반도체")
    out(table(["노드", "역할", "CPU(코어)", "메모리", "AI반도체", "상태"],
              [[n.name, "제어 노드" if n.control_plane else "작업 노드", cores(n.alloc.get("cpu", 0)), gib(n.alloc.get("memory", 0)), accel_text(n), "Ready" if n.ready else "NotReady"] for n in nodes],
              right=(2, 3)))
    workers = [n for n in nodes if not n.control_plane and n.ready and not n.unschedulable]
    kinds = {}
    for n in workers:
        for a in n.accels:
            kinds[a["kind"]] = kinds.get(a["kind"], 0) + a["count"]
    total = sum(kinds.values())
    out(kv("작업 노드 수", f"{len(workers)}대 ({', '.join(n.name for n in workers)})"))
    out(kv("AI반도체 수", f"{total}개 ({', '.join(f'{k} {v}개' for k, v in sorted(kinds.items()))})"))
    out("")
    out("  ▶ 시험용 작업 묶음 (conf/bundle.json)")
    out(table(["작업", "유형", "우선순위", "CPU", "메모리", "AI반도체 요청", "GPU 메모리", "작업 크기", "통신 그룹"], bundle_rows(b), right=(3, 4, 6, 7)))
    nk = {}
    for j in b["jobs"]:
        nk[j["kind"]] = nk.get(j["kind"], 0) + 1
    out(kv("시험용 작업 묶음", f"{len(b['jobs'])}개 ({', '.join(f'{k} 작업 {v}개' for k, v in nk.items())})" + (f" · 추가 제출 작업 1개({b['extra']['kind']}, 우선순위 선점 확인용)" if b.get("extra") else "")))
    # 묶음의 작업마다 놓을 수 있는 노드가 있는지 (노드 조건·AI반도체 종류·GPU 메모리)
    st = State(snap)
    problems = []
    for j in b["jobs"] + ([b["extra"]] if b.get("extra") else []):
        p = as_pod(j, b, cfg)
        if not any(st.static_ok(p, n)[0] and all(n.alloc.get(k, 0) >= v for k, v in p.req.items()) for n in st.nodes):
            problems.append(f"{j['name']}: 요청을 만족하는 노드 없음")
    need, have = {}, {}
    for j in b["jobs"]:
        for k, v in j.get("accel", {}).items():
            need[k] = need.get(k, 0) + v
    for n in workers:
        for a in n.accels:
            have[a["resource"]] = have.get(a["resource"], 0) + a["count"]
    for k, v in need.items():
        if have.get(k, 0) < v:
            problems.append(f"{k}: 묶음 요청 {v}개 > 클러스터 {have.get(k, 0)}개")
    out(kv("작업 묶음 준비 상태", "준비됨 (모든 작업에 배치할 수 있는 노드가 있음)" if not problems else "문제 있음: " + "; ".join(problems)))
    out("")
    out("  ▶ 제어 평면 (자원할당 스케줄러)")
    reg = registry()
    out(kv("자원할당 스케줄러", allocator_text(reg)))
    ns_ok = kube.get_or_none(["namespace", b["namespace"]]) is not None
    pcs = {p["metadata"]["name"]: p.get("value") for p in kube.get(["priorityclasses"])["items"]}
    pc_missing = [k for k in b["priorityClasses"] if k not in pcs]
    out(kv("시험 네임스페이스", f"{b['namespace']} ({'준비됨' if ns_ok else '없음'})"))
    out(kv("우선순위 클래스", ", ".join(f"{k}({v})" for k, v in b["priorityClasses"].items()) + (" (준비됨)" if not pc_missing else f" (없음: {', '.join(pc_missing)})")))
    if not ns_ok or pc_missing:
        problems.append("시험 네임스페이스·우선순위 클래스 없음 (./alloc-algo-test.sh setup 실행)")
    if not reg or not reg["alive"]:
        problems.append("자원할당 스케줄러가 실행 중이 아님 (./okestro-allocator start)")
    if len(workers) < 1 or total < 1:
        problems.append("AI반도체가 등록된 작업 노드 없음")
    out("")
    out(kv("확인 결과", "준비 완료" if not problems else "준비 안 됨: " + "; ".join(problems)))
    save("check.json", {"time": kube.now_iso(), "server_version": sv, "kubectl_version": cv, "nodes": [node_json(n) for n in nodes],
                        "workers": [n.name for n in workers], "simulated": sim, "accel_total": total, "accel_kinds": kinds, "bundle": b, "allocator": reg, "problems": problems})
    return 0 if not problems else 1


# ---------------------------------------------------------------- algos
def algos(_args):
    out(rule(f"[자원할당 알고리즘] 제어 평면에 등록된 알고리즘  (ConfigMap {SYSTEM_NS}/{REGISTRY_CM})"))
    reg = registry()
    if not reg:
        out("  스케줄러 등록 정보가 없습니다. ./okestro-allocator start 로 스케줄러를 시작하세요.")
        return 1
    out(kv("자원할당 스케줄러", allocator_text(reg)))
    out("")
    out(table(["번호", "알고리즘", "실행 이름", "스케줄러 이름(schedulerName)", "할당 방식"],
              [[i, a["name"], a["key"], a["scheduler"], a["summary"]] for i, a in enumerate(reg["algorithms"], 1)], right=(0,)))
    for a in reg["algorithms"]:
        if a.get("solver"):
            out(kv(f"{a['key']} 솔버", a["solver"], 28))
    out("")
    out(kv("등록된 자원할당 알고리즘 수", f"{len(reg['algorithms'])}종 ({', '.join(a['key'] for a in reg['algorithms'])})", 28))
    out(kv("알고리즘 선택 방법", "작업(파드)의 spec.schedulerName 에 위 스케줄러 이름을 지정", 28))
    save("algos.json", {"time": kube.now_iso(), "registry": reg})
    return 0 if reg["alive"] and reg["algorithms"] else 1


# ---------------------------------------------------------------- run
def collect(ns, run_id, names, bundle):
    """클러스터에서 작업별 현재 파드 상태를 읽는다."""
    pods = kube.pods(ns, f"{PREFIX}bundle={run_id}")
    jobs = {j["name"]: j for j in bundle["jobs"] + ([bundle["extra"]] if bundle.get("extra") else [])}
    items = []
    for name in names:
        mine = [p for p in pods if p["metadata"].get("labels", {}).get(PREFIX + "job") == name]
        live = [p for p in mine if "deletionTimestamp" not in p["metadata"]] or mine
        live.sort(key=lambda p: p["metadata"].get("creationTimestamp", ""))
        j = jobs[name]
        it = {"job": name, "kind": j["kind"], "priority": bundle["priorityClasses"].get(j["priorityClass"], 0), "cpu": j["cpu"], "memory": j["memory"],
              "accel": j.get("accel", {}), "gpu_mem_gib": j.get("gpuMemGiB"), "size": j.get("size", 1), "comm_group": j.get("commGroup"), "comm_cost": j.get("commCost"),
              "pod": None, "node": None, "phase": "없음", "scheduler": None, "algorithm": None, "decision": None, "pending_reason": None, "pods_seen": len(mine)}
        if live:
            p = live[-1]
            md, spec, st = p["metadata"], p.get("spec", {}), p.get("status", {})
            ann = md.get("annotations", {})
            dec = None
            try:
                dec = json.loads(ann.get(PREFIX + "decision", "null"))
            except ValueError:
                pass
            sched_at = next((c.get("lastTransitionTime") for c in st.get("conditions", []) if c.get("type") == "PodScheduled" and c.get("status") == "True"), None)
            it.update({"pod": md["name"], "node": spec.get("nodeName"), "phase": st.get("phase", "Pending"), "scheduler": spec.get("schedulerName"),
                       "algorithm": ann.get(PREFIX + "algorithm"), "decision": dec, "pending_reason": ann.get(PREFIX + "pending-reason"),
                       "pod_priority": spec.get("priority"), "created": md.get("creationTimestamp"), "scheduled_at": sched_at,
                       "deleting": "deletionTimestamp" in md})
        items.append(it)
    return items


placed = lambda it: bool(it["node"]) and it["phase"] == "Running" and not it.get("deleting")


def state_text(it):
    if placed(it):
        return f"{it['job']}→{it['node']}"
    if it["node"]:
        return f"{it['job']}→{it['node']}(시작 중)"
    return f"{it['job']} 대기"


def wait_jobs(ns, run_id, names, bundle, t0, need, pending_ok=(), seen=None):
    """need 의 작업이 모두 배치·실행될 때까지 기다린다. 대기 사유가 붙고 5초 동안 변화가 없으면 그 상태로 돌아온다.
    pending_ok: 대기 상태(스케줄러가 대기 사유를 남김)가 될 때까지 기다릴 작업. seen: 이미 출력한 상태(같으면 다시 출력하지 않는다)."""
    last, last_change = seen, time.time()
    while True:
        items = collect(ns, run_id, names, bundle)
        sig = tuple((it["job"], it["pod"], it["node"], it["phase"], bool(it["pending_reason"])) for it in items)
        now = time.time()
        if sig != last:
            last, last_change = sig, now
            n = sum(1 for it in items if placed(it))
            out(f"  진행 [{n}/{len(items)}] 경과 {now - t0:5.1f}초  " + ", ".join(state_text(it) for it in items))
        by = {it["job"]: it for it in items}
        if all(placed(by[j]) for j in need) and all(by[j]["pod"] and not by[j]["node"] and not by[j].get("deleting") and by[j]["pending_reason"] for j in pending_ok):
            return items, now - t0, True, sig
        stuck = [it for it in items if not placed(it)]
        if stuck and all(it["pending_reason"] for it in stuck) and now - last_change > 5 and not pending_ok:
            return items, now - t0, False, sig
        if now - t0 > TIMEOUT:
            return items, now - t0, False, sig
        time.sleep(0.25)


def placement_table(items, snap):
    rows = []
    for it in items:
        n = snap.nodes.get(it["node"]) if it["node"] else None
        dev = "-"
        if n:
            dev = ", ".join(f"{a['kind']} {a['product']}" for a in n.accels if a["resource"] in it["accel"]) or "-"
        d = it["decision"] or {}
        why = d.get("rule", "")
        if "score" in d:
            why += f" (점수 {d['score']:.2f})"
        if d.get("preempted"):
            why += " ← " + ", ".join(f"{v['job']}(우선순위 {v['priority']})" for v in d["preempted"])
        state = "실행 중" if placed(it) else ("대기 (선점됨)" if it.get("preempted") else ("대기" if it["pod"] else "없음"))
        rows.append([it["job"], it["kind"], it["priority"], ", ".join(f"{k} ×{v}" for k, v in it["accel"].items()),
                     f"{it['gpu_mem_gib']} GiB" if it["gpu_mem_gib"] else "-", it["node"] or "-", dev, state, why or (it["pending_reason"] or "")[:60]])
    return table(["작업", "유형", "우선순위", "AI반도체 요청", "GPU 메모리", "배치 노드", "배치된 AI반도체", "상태", "배치 근거"], rows, right=(2, 4))


def node_usage(snap_objs_nodes, pod_objs, cfg):
    """시험 도구가 직접 계산한 노드별 사용량 (스케줄러 계산과 독립)."""
    acc = [a["resource"] for a in cfg["accelerators"]]
    usage = {}
    for p in pod_objs:
        node = p.get("spec", {}).get("nodeName")
        if not node or p.get("status", {}).get("phase") in ("Succeeded", "Failed"):
            continue
        u = usage.setdefault(node, {})
        for c in p["spec"].get("containers", []):
            r = c.get("resources", {})
            req = dict(r.get("limits", {}))
            req.update(r.get("requests", {}))
            for k, v in req.items():
                if k in ("cpu", "memory") or k in acc:
                    u[k] = u.get(k, 0) + quantity(k, v)
    rows = []
    for n in snap_objs_nodes:
        al = n["status"].get("allocatable", {})
        cap = {k: quantity(k, v) for k, v in al.items() if k in ("cpu", "memory") or k in acc}
        rows.append({"node": n["metadata"]["name"], "cap": cap, "used": usage.get(n["metadata"]["name"], {})})
    return rows


def usage_table(usage, cfg):
    kind = {a["resource"]: a["kind"] for a in cfg["accelerators"]}
    rows = []
    for u in usage:
        acc = [k for k in kind if k in u["cap"]]
        if not acc and not u["used"]:
            continue
        acc_txt = ", ".join(f"{kind[k]} {u['used'].get(k, 0)}/{u['cap'][k]}" for k in acc) or "-"
        tot, used = sum(u["cap"][k] for k in acc), sum(u["used"].get(k, 0) for k in acc)
        rows.append([u["node"], acc_txt, f"{used / tot * 100:.0f}%" if tot else "-",
                     f"{cores(u['used'].get('cpu', 0))}/{cores(u['cap'].get('cpu', 0))}", f"{gib(u['used'].get('memory', 0))} / {gib(u['cap'].get('memory', 0))}"])
    return table(["노드", "AI반도체 사용/전체", "AI반도체 사용률", "CPU 사용/전체(코어)", "메모리 사용/전체"], rows, right=(2, 3, 4))


# 알고리즘별 규칙 검증 함수 등록부 (확장 지점). 키: 알고리즘 실행 이름, 값: [fn(ctx) -> [{name, ok, detail}]]
RULE_CHECKS = {}


def register_rule_check(algo, fn):
    """알고리즘별 규칙 검증 함수를 등록한다. fn 은 ctx(dict: algo, sched, items, usage, snap, cfg, phase1, extra)를 받아
    검증 항목 목록을 돌려준다. 기본 등록부는 비어 있으며, 이후 버전에서 공개할 예정인 검증이 이 자리에 들어갑니다."""
    RULE_CHECKS.setdefault(algo, []).append(fn)


def verify(algo, sched, items, usage, snap, cfg, phase1=None, extra=None):
    """배치 결과 검증 (클러스터 상태를 시험 도구가 직접 읽어 계산). [{name, ok, detail}]"""
    v = []
    # 1) 노드 자원 용량 초과 여부
    over = []
    for u in usage:
        for k, used in u["used"].items():
            if used > u["cap"].get(k, 0):
                over.append(f"{u['node']} {k} {used}>{u['cap'].get(k, 0)}")
    v.append({"name": "노드 자원 용량 초과 없음", "ok": not over, "detail": "모든 노드에서 요청 합계 ≤ 할당 가능량 (CPU·메모리·AI반도체)" if not over else "; ".join(over)})
    # 2) 작업 제약 (AI반도체 종류, GPU 메모리)
    bad = []
    for it in items:
        if not it["node"]:
            continue
        n = snap.nodes.get(it["node"])
        for res in it["accel"]:
            a = n.accel(res) if n else None
            if not a:
                bad.append(f"{it['job']}: {it['node']}에 {res} 없음")
            elif it["gpu_mem_gib"] and a["mem_mib"] is not None and a["mem_mib"] < it["gpu_mem_gib"] * 1024:
                bad.append(f"{it['job']}: GPU 메모리 {a['mem_mib'] / 1024:.0f}GiB < 요구 {it['gpu_mem_gib']}GiB")
    v.append({"name": "작업 제약 충족 (AI반도체 종류·GPU 메모리)", "ok": not bad, "detail": "배치된 작업 모두 요청한 AI반도체가 있는 노드에 놓임" if not bad else "; ".join(bad)})
    # 3) 스케줄러 귀속
    wrong = [it["job"] for it in items if it["node"] and (it["scheduler"] != sched or it["algorithm"] != algo or not (it["decision"] or {}).get("allocator"))]
    v.append({"name": "선택한 알고리즘으로 배치됨", "ok": not wrong and any(it["node"] for it in items),
              "detail": f"배치된 파드의 schedulerName = {sched}, 스케줄러 결정 기록 있음" if not wrong else "불일치: " + ", ".join(wrong)})
    # 4) 제출한 작업 묶음 할당 (우선순위 선점은 추가 작업을 제출하기 전의 묶음 기준)
    base = phase1 if phase1 is not None else items
    n_ok = sum(1 for it in base if placed(it))
    v.append({"name": "작업 전부 할당" + (" (추가 작업 제출 전)" if phase1 is not None else ""), "ok": bool(base) and n_ok == len(base),
              "detail": f"{n_ok}/{len(base)}개 작업이 노드에 배치되어 실행 중"})
    # 5) 알고리즘별 규칙 검증 (등록된 것만)
    ctx = {"algo": algo, "sched": sched, "items": items, "usage": usage, "snap": snap, "cfg": cfg, "phase1": phase1, "extra": extra}
    for fn in RULE_CHECKS.get(algo, []):
        v.extend(fn(ctx))
    return v


def verify_table(v):
    return table(["검증 항목", "결과", "내용"], [[x["name"], "통과" if x["ok"] else "실패", x["detail"]] for x in v])


def run(args):
    algo = args.algo
    cfg, b = load_config(), load_bundle()
    ns = b["namespace"]
    reg = registry()
    entry = next((a for a in (reg or {}).get("algorithms", []) if a["key"] == algo), None)
    title = entry["name"] if entry else SHORT.get(algo, algo)
    out(rule(f"[자원 할당] 알고리즘: {title}" + (f"  (schedulerName: {entry['scheduler']})" if entry else "")))
    if not reg or not reg["alive"]:
        out(kv("자원할당 스케줄러", allocator_text(reg)))
        out("  스케줄러가 실행 중이 아니어서 할당을 진행할 수 없습니다.")
        return 1
    if not entry:
        out(f"  제어 평면에 '{algo}' 알고리즘이 등록되어 있지 않습니다. (등록: {', '.join(a['key'] for a in reg['algorithms'])})")
        return 1
    sched = entry["scheduler"]
    out(kv("자원할당 스케줄러", allocator_text(reg)))
    out(kv("할당 방식", entry["summary"]))
    cleanup_jobs(ns)
    node_objs = kube.nodes()
    out("")
    out("  ▶ 할당 전 노드별 자원 사용")
    out(usage_table(node_usage(node_objs, kube.pods(), cfg), cfg))
    out("")
    run_id = f"{algo}-{time.strftime('%Y%m%d-%H%M%S')}"
    names = [j["name"] for j in b["jobs"]]
    out(f"  ▶ 작업 묶음 제출 ({len(names)}개, 묶음 ID {run_id})")
    t0 = time.time()
    for i, j in enumerate(b["jobs"], 1):
        kube.apply(job_manifest(j, b, sched, algo, run_id, i, len(names)))
        out(f"  제출 [{i}/{len(names)}] {j['name']}  ({j['kind']}, 우선순위 {b['priorityClasses'].get(j['priorityClass'], 0)}, " + ", ".join(f"{k} ×{v}" for k, v in j.get("accel", {}).items()) + ")")
    t_sub = time.time() - t0
    items, secs, ok, _ = wait_jobs(ns, run_id, names, b, t0, need=names)
    snap = Snapshot.load(cfg)
    pod_objs = kube.pods()
    usage = node_usage(node_objs, pod_objs, cfg)
    out("")
    out(f"  ▶ 작업별 배치 결과 ({title})")
    out(table_for(items, snap))
    phase1, phase1_secs, extra_name, events, extra_secs = None, None, None, [], None
    result_items = items
    if algo == "priority" and b.get("extra"):
        phase1, phase1_secs = items, secs
        ex = b["extra"]
        extra_name = ex["name"]
        out("")
        out(f"  ▶ 우선순위가 높은 {ex['kind']} 작업 추가 제출 (제출 전 노드별 자원 사용)")
        out(usage_table(usage, cfg))
        t1 = time.time()
        kube.apply(job_manifest(ex, b, sched, algo, run_id, len(names) + 1, 0))
        out(f"  제출 [추가] {ex['name']}  ({ex['kind']}, 우선순위 {b['priorityClasses'].get(ex['priorityClass'], 0)}, " + ", ".join(f"{k} ×{v}" for k, v in ex.get("accel", {}).items()) + ")")
        all_names = names + [extra_name]
        items2, extra_secs, ok2, sig = wait_jobs(ns, run_id, all_names, b, t1, need=[extra_name])
        # 선점된 작업의 새 파드가 대기 상태로 보일 때까지 잠깐 더 기다린다
        dec = next((it["decision"] or {} for it in items2 if it["job"] == extra_name), {})
        victims = [x["job"] for x in dec.get("preempted") or []]
        if victims:
            out("  선점된 작업이 대기 상태로 돌아오는 것을 확인하는 중… (Job 컨트롤러가 파드를 다시 만들기까지 10초쯤 걸립니다)")
            items2, _, ok3, _ = wait_jobs(ns, run_id, all_names, b, t1, need=[n for n in all_names if n not in victims], pending_ok=victims, seen=sig)
            ok2 = ok2 and ok3
        for it in items2:
            it["preempted"] = it["job"] in victims
        ok = ok and ok2
        snap = Snapshot.load(cfg)
        pod_objs = kube.pods()
        usage = node_usage(node_objs, pod_objs, cfg)
        evs = kube.get(["events", "-n", ns])["items"]
        events = [{"reason": e.get("reason"), "pod": e.get("involvedObject", {}).get("name"), "message": e.get("message"), "time": e.get("lastTimestamp")}
                  for e in evs if e.get("source", {}).get("component") == "okestro-allocator" and e.get("reason") == "Preempted"]
        out("")
        out(f"  ▶ 추가 제출 후 배치 결과 ({title})")
        out(table_for(items2, snap))
        for e in events:
            out(f"  선점 이벤트: {e['pod']}: {e['message']}")
        result_items = items2
    out("")
    out("  ▶ 할당 후 노드별 자원 사용 (시험 도구가 클러스터 상태에서 직접 계산)")
    out(usage_table(usage, cfg))
    checks = verify(algo, sched, result_items, usage, snap, cfg, phase1=phase1, extra=extra_name)
    normal = all(c["ok"] for c in checks)
    out("")
    out("  ▶ 할당 결과 검증")
    out(verify_table(checks))
    d0 = next(((it["decision"] or {}) for it in result_items if it["decision"]), {})
    compute = sorted({(it["decision"] or {}).get("cycle"): (it["decision"] or {}).get("compute_ms") for it in result_items if it["decision"]}.items())
    compute_ms = round(sum(v for _, v in compute if v is not None), 3)
    n_placed = sum(1 for it in (phase1 or items) if placed(it))
    out("")
    out(kv("할당 성공 작업 수", f"{n_placed}/{len(names)}개" + (f" · 추가 작업 {sum(1 for it in result_items if it['job'] == extra_name and placed(it))}/1개 (선점 {sum(1 for it in result_items if it.get('preempted'))}개)" if extra_name else "")))
    out(kv("할당 소요 시간", f"제출→전체 실행 {(phase1_secs if phase1 else secs):.1f}초 (제출 {t_sub:.1f}초 포함)" + (f" · 추가 작업 제출→실행 {extra_secs:.1f}초" if extra_secs is not None else "") + f" · 알고리즘 계산 {compute_ms:g}ms"))
    if algo == "milp":
        out(kv("최적화 결과", f"목적함수 {d0.get('objective')} = 최대 노드 부하 {d0.get('max_load')} + 통신 비용 {d0.get('comm_cost')} · 솔버 {d0.get('solver')} ({d0.get('status')})"))
    out(kv("정상 할당 여부", "정상 할당" if normal else "비정상 (검증 실패 항목 있음)"))
    sim = any(n.simulated for n in snap.nodes.values())
    if sim:
        out(kv("노드 종류", SIM_NOTE))
    save(f"{algo}.json", {"algorithm": algo, "simulated": sim, "name": title, "scheduler": sched, "run_id": run_id, "time": kube.now_iso(), "normal": normal,
                          "submitted": len(names), "placed": n_placed, "seconds": round(phase1_secs if phase1 else secs, 2), "submit_seconds": round(t_sub, 2),
                          "extra": extra_name, "extra_seconds": round(extra_secs, 2) if extra_secs is not None else None, "compute_ms": compute_ms,
                          "items": result_items, "phase1": phase1, "events": events, "checks": checks, "usage": usage,
                          "nodes": [node_json(snap.nodes[k]) for k in sorted(snap.nodes)], "decision": {k: v for k, v in d0.items() if k != "scores"}})
    out(kv("결과 파일", f"results/{algo}.json"))
    return 0 if normal else 1


def table_for(items, snap):
    return placement_table(items, snap)


# ---------------------------------------------------------------- report
def cell(it):
    if it is None:
        return "-"
    if placed(it):
        return it["node"]
    return "대기 (선점됨)" if it.get("preempted") else "대기"


def report(_args):
    out(rule("[결과 비교·판정] 자원할당 알고리즘별 할당 결과"))
    reg = registry()
    res = {a: load(f"{a}.json") for a in ORDER}
    have = [a for a in ORDER if res[a]]
    if not have:
        out("  할당 결과가 없습니다. 먼저 ./alloc-algo-test.sh run util|milp|priority 를 실행하세요.")
        return 2
    out("  ▶ 알고리즘별 할당 결과")
    rows = []
    for a in ORDER:
        r = res[a]
        if not r:
            rows.append([SHORT[a], "-", "미실행", "-", "-", "-", "-", "-"])
            continue
        over = next((c for c in r["checks"] if c["name"].startswith("노드 자원 용량")), {"ok": False})
        cons = next((c for c in r["checks"] if c["name"].startswith("작업 제약")), {"ok": False})
        placed_txt = f"{r['placed']}/{r['submitted']}"
        if r.get("extra"):
            ex = next((it for it in r["items"] if it["job"] == r["extra"]), None)
            placed_txt += f" + 추가 {1 if ex and placed(ex) else 0}/1 (선점 {sum(1 for it in r['items'] if it.get('preempted'))})"
        rows.append([r["name"], r["submitted"] + (1 if r.get("extra") else 0), placed_txt, "없음" if over["ok"] else "있음", "없음" if cons["ok"] else "있음",
                     f"{r['compute_ms']:g}ms", f"{r['seconds']:.1f}초", "정상" if r["normal"] else "비정상"])
    out(table(["알고리즘", "제출 작업 수", "할당 성공 작업 수", "노드 용량 초과", "제약 위반", "알고리즘 계산 시간", "제출→전체 실행", "할당 결과"], rows, right=(1, 5, 6)))
    out(kv("결과 기준(묶음 ID)", ", ".join(res[a]["run_id"] for a in have)))
    out("")
    out("  ▶ 같은 작업 묶음의 배치 결과 비교 (작업별 배치 노드)")
    names = []
    for a in have:
        for it in res[a]["items"]:
            if it["job"] not in names:
                names.append(it["job"])
    rows = []
    for n in names:
        ref = next(it for a in have for it in res[a]["items"] if it["job"] == n)
        rows.append([n + (" (추가)" if any(res[a].get("extra") == n for a in have) else ""), ref["kind"], ref["priority"]] +
                    [cell(next((it for it in res[a]["items"] if it["job"] == n), None)) if res[a] else "미실행" for a in ORDER])
    out(table(["작업", "유형", "우선순위"] + [SHORT[a] for a in ORDER], rows, right=(2,)))
    base = [n for n in names if all(any(it["job"] == n for it in res[a]["items"]) for a in have)]
    sig = {a: tuple(cell(next(it for it in res[a]["items"] if it["job"] == n)) for n in base) for a in have}
    distinct = len(set(sig.values()))
    pairs = []
    for i, a in enumerate(have):
        for c in have[i + 1:]:
            d = sum(1 for x, y in zip(sig[a], sig[c]) if x != y)
            pairs.append(f"{SHORT[a]}↔{SHORT[c]} {d}개 작업")
    out(kv("배치 결과 차이", (f"알고리즘 {len(have)}종 중 서로 다른 배치 {distinct}가지" + (f" (다르게 배치된 작업 수: {', '.join(pairs)})" if pairs else "")) if len(have) > 1 else "비교할 결과가 1종뿐임"))
    normal = [a for a in have if res[a]["normal"]]
    registered = [a["key"] for a in (reg or {}).get("algorithms", [])]
    counted = [a for a in normal if a in registered]
    verdict = len(counted) >= CRITERION
    out("")
    out("  ▶ 판정")
    out(kv("제어 평면 등록 알고리즘 수", f"{len(registered)}종 ({', '.join(registered) or '없음'})", 30))
    out(kv("정상 할당이 확인된 알고리즘 수", f"{len(counted)}종" + (f" ({', '.join(SHORT[a] for a in counted)})" if counted else ""), 30))
    out(kv("판정기준", f"{CRITERION}종 이상", 30))
    out(kv("판정", "충족" if verdict else "미충족", 30))
    sim = any(res[a].get("simulated") for a in have)
    if sim:
        out(kv("노드 종류", SIM_NOTE, 30))
    save("report.json", {"time": kube.now_iso(), "simulated": sim, "registered": registered, "normal": counted, "count": len(counted), "criterion": CRITERION, "verdict": verdict,
                         "distinct": distinct, "matrix": {"jobs": names, "base": base, "cells": {a: {n: cell(next((it for it in res[a]["items"] if it["job"] == n), None)) for n in names} for a in have}},
                         "rows": [{"algorithm": a, "name": res[a]["name"], "normal": res[a]["normal"], "placed": res[a]["placed"], "submitted": res[a]["submitted"],
                                   "seconds": res[a]["seconds"], "compute_ms": res[a]["compute_ms"], "extra": res[a].get("extra")} for a in have]})
    return 0


def snapshot(_args):
    """지금 클러스터 상태를 JSON으로 출력한다 (읽기 전용, 외부 화면 연동용)."""
    cfg, b = load_config(), load_bundle()
    ns = b["namespace"]
    node_objs, pod_objs = kube.nodes(), kube.pods()
    snap = Snapshot(node_objs, pod_objs, cfg)
    usage = {u["node"]: u for u in node_usage(node_objs, pod_objs, cfg)}
    pods = []
    for p in snap.pods:
        if p.ns != ns:
            continue
        dec = None
        try:
            dec = json.loads(p.ann.get(PREFIX + "decision", "null"))
        except ValueError:
            pass
        pods.append({"pod": p.name, "job": p.job, "kind": {v: k for k, v in KIND_LABEL.items()}.get(p.labels.get(PREFIX + "kind", ""), "-"), "priority": p.priority,
                     "algorithm": p.ann.get(PREFIX + "algorithm") or p.labels.get(PREFIX + "algorithm"), "scheduler": p.scheduler, "node": p.node, "phase": p.phase,
                     "deleting": p.deleting, "accel": p.accel_req, "gpu_mem_gib": p.gpu_mem_gib or None, "created": p.created,
                     "rule": (dec or {}).get("rule"), "pending_reason": p.ann.get(PREFIX + "pending-reason"), "preempted": (dec or {}).get("preempted")})
    pods.sort(key=lambda x: (x["job"], x["created"]))
    sv, _ = kube.versions()
    print(json.dumps({"time": kube.now_iso(), "server_version": sv, "namespace": ns, "allocator": registry(),
                      "nodes": [dict(node_json(snap.nodes[k]), usage=usage.get(k, {})) for k in sorted(snap.nodes)], "pods": pods}, ensure_ascii=False))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="alloc_test")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("prepare", "check", "algos", "report", "clean", "snapshot"):
        sub.add_parser(name)
    r = sub.add_parser("run")
    r.add_argument("algo", choices=ORDER)
    args = ap.parse_args(argv)
    fn = {"prepare": prepare, "check": check, "algos": algos, "run": run, "report": report, "clean": clean, "snapshot": snapshot}.get(args.cmd)
    if not fn:
        ap.print_help()
        return 1
    try:
        return fn(args)
    except kube.KubeError as e:
        out(f"  [오류] {e}")
        return 2
    except KeyboardInterrupt:
        out("  중단했습니다.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
