# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""Kubernetes API 접근 (kubectl 호출). 표준 라이브러리만 쓴다."""
import datetime
import json
import os
import subprocess

KUBECTL = os.environ.get("KUBECTL", "kubectl")


class KubeError(RuntimeError):
    pass


def run(args, input=None, timeout=60, check=True):
    try:
        p = subprocess.run([KUBECTL] + list(args), input=input, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise KubeError(f"kubectl 을 찾을 수 없습니다 ({KUBECTL}). PATH 또는 KUBECTL 환경 변수를 확인하세요.")
    except subprocess.TimeoutExpired:
        raise KubeError(f"kubectl {' '.join(args[:3])} … 응답 시간 초과({timeout}초)")
    if check and p.returncode != 0:
        raise KubeError(f"kubectl {' '.join(args[:4])} … 실패: {(p.stderr or p.stdout).strip()[:400]}")
    return p


def get(args):
    """kubectl get … -o json 결과(dict)."""
    return json.loads(run(["get"] + list(args) + ["-o", "json"]).stdout)


def get_or_none(args):
    p = run(["get"] + list(args) + ["-o", "json"], check=False)
    return json.loads(p.stdout) if p.returncode == 0 and p.stdout.strip() else None


def nodes():
    return get(["nodes"])["items"]


def pods(namespace=None, selector=None):
    a = ["pods"] + (["-n", namespace] if namespace else ["-A"]) + (["-l", selector] if selector else [])
    return get(a)["items"]


def apply(obj):
    """dict 또는 dict 목록을 kubectl apply."""
    items = obj if isinstance(obj, list) else [obj]
    doc = {"apiVersion": "v1", "kind": "List", "items": items}
    return run(["apply", "-f", "-"], input=json.dumps(doc)).stdout.strip()


def create(obj, check=True):
    return run(["create", "-f", "-"], input=json.dumps(obj), check=check)


def patch(kind, name, body, namespace=None, check=True):
    a = ["patch", kind, name, "--type", "merge", "-p", json.dumps(body, ensure_ascii=False)]
    return run(a + (["-n", namespace] if namespace else []), check=check)


def bind(namespace, pod, node):
    """파드를 노드에 배치한다 (스케줄러가 쓰는 Binding API)."""
    body = {"apiVersion": "v1", "kind": "Binding", "metadata": {"name": pod, "namespace": namespace},
            "target": {"apiVersion": "v1", "kind": "Node", "name": node}}
    return run(["create", "--raw", f"/api/v1/namespaces/{namespace}/pods/{pod}/binding", "-f", "-"], input=json.dumps(body))


def delete(kind, name, namespace=None, grace=None, wait=False, check=False):
    a = ["delete", kind, name, f"--wait={'true' if wait else 'false'}", "--ignore-not-found"]
    if namespace:
        a += ["-n", namespace]
    if grace is not None:
        a += [f"--grace-period={grace}"]
    return run(a, check=check, timeout=120)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def event(pod, reason, message, type_="Normal", component="okestro-allocator"):
    """파드에 이벤트를 남긴다 (kubectl describe pod 의 Events 에 보인다). 실패해도 할당에는 영향이 없다."""
    md = pod["metadata"]
    t = now_iso()
    ev = {"apiVersion": "v1", "kind": "Event",
          "metadata": {"generateName": md["name"] + ".", "namespace": md["namespace"]},
          "involvedObject": {"apiVersion": "v1", "kind": "Pod", "name": md["name"], "namespace": md["namespace"], "uid": md.get("uid", "")},
          "reason": reason, "message": message[:1000], "type": type_, "source": {"component": component},
          "firstTimestamp": t, "lastTimestamp": t, "count": 1}
    create(ev, check=False)


def versions():
    p = run(["version", "-o", "json"], check=False)
    try:
        d = json.loads(p.stdout)
        return (d.get("serverVersion") or {}).get("gitVersion"), (d.get("clientVersion") or {}).get("gitVersion")
    except ValueError:
        return None, None
