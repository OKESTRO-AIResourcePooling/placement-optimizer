# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""시험 도구: 작업 매니페스트, 배치 결과 검증, 결과 비교·판정."""
import json

import pytest

from alloc_test import cli
from okestro_alloc import PREFIX
from okestro_alloc.model import Snapshot

from cluster import CFG, node


def item(job, node_name, accel=None, gpu_mem=None, sched="okestro-util", algo="util", phase="Running"):
    return {"job": job, "node": node_name, "phase": phase, "accel": accel or {"nvidia.com/gpu": 1}, "gpu_mem_gib": gpu_mem,
            "scheduler": sched, "algorithm": algo, "decision": {"allocator": "okestro-allocator/2.0.0"}, "priority": 0}


def usage(node_name, cap, used):
    return {"node": node_name, "cap": cap, "used": used}


@pytest.fixture
def snap():
    return Snapshot([node("g1", gpu=2, gpu_mem_mib=24564), node("n1", npu=1)], [], CFG)


@pytest.fixture(autouse=True)
def clean_rules():
    saved = dict(cli.RULE_CHECKS)
    cli.RULE_CHECKS.clear()
    yield
    cli.RULE_CHECKS.clear()
    cli.RULE_CHECKS.update(saved)


def test_job_manifest_carries_attributes():
    b = cli.load_bundle()
    j = b["jobs"][1]
    m = cli.job_manifest(j, b, "okestro-milp", "milp", "run-1", 2, 4)
    t = m["spec"]["template"]
    assert m["kind"] == "Job" and t["spec"]["schedulerName"] == "okestro-milp"
    ann = t["metadata"]["annotations"]
    assert ann[PREFIX + "order"] == "2" and ann[PREFIX + "bundle-size"] == "4" and ann[PREFIX + "comm-group"] == j["commGroup"]
    assert t["metadata"]["labels"][PREFIX + "bundle"] == "run-1"
    res = t["spec"]["containers"][0]["resources"]
    assert res["limits"] == res["requests"] and res["limits"]["nvidia.com/gpu"] == "1"


def test_as_pod_matches_scheduler_view():
    b = cli.load_bundle()
    p = cli.as_pod(b["jobs"][0], b, CFG)
    assert p.accel_req == {"nvidia.com/gpu": 1} and p.gpu_mem_gib == b["jobs"][0]["gpuMemGiB"]
    assert p.priority == b["priorityClasses"][b["jobs"][0]["priorityClass"]]


def test_verify_normal(snap):
    items = [item("a", "g1"), item("b", "g1")]
    v = cli.verify("util", "okestro-util", items, [usage("g1", {"nvidia.com/gpu": 2}, {"nvidia.com/gpu": 2})], snap, CFG)
    assert [x["ok"] for x in v] == [True, True, True, True]
    assert v[-1]["name"] == "작업 전부 할당"


def test_verify_detects_overcommit_wrong_kind_and_scheduler(snap):
    items = [item("a", "g1"), item("b", "n1"), item("c", "g1", gpu_mem=40, sched="default-scheduler")]
    v = {x["name"]: x for x in cli.verify("util", "okestro-util", items, [usage("g1", {"nvidia.com/gpu": 2}, {"nvidia.com/gpu": 3})], snap, CFG)}
    assert not v["노드 자원 용량 초과 없음"]["ok"]
    bad = v["작업 제약 충족 (AI반도체 종류·GPU 메모리)"]
    assert not bad["ok"] and "n1에 nvidia.com/gpu 없음" in bad["detail"] and "GPU 메모리" in bad["detail"]
    assert not v["선택한 알고리즘으로 배치됨"]["ok"] and "c" in v["선택한 알고리즘으로 배치됨"]["detail"]


def test_verify_counts_unplaced(snap):
    items = [item("a", "g1"), item("b", None, phase="Pending")]
    v = cli.verify("milp", "okestro-milp", [dict(x, scheduler="okestro-milp", algorithm="milp") for x in items], [], snap, CFG)
    assert v[-1]["ok"] is False and v[-1]["detail"].startswith("1/2")


def test_verify_priority_uses_bundle_before_extra(snap):
    phase1 = [item("a", "g1", sched="okestro-priority", algo="priority")]
    after = phase1 + [item("x", "g1", sched="okestro-priority", algo="priority")]
    v = cli.verify("priority", "okestro-priority", after, [], snap, CFG, phase1=phase1, extra="x")
    assert v[-1]["name"] == "작업 전부 할당 (추가 작업 제출 전)" and v[-1]["ok"]


def test_rule_check_extension_point(snap):
    seen = {}

    def rule(ctx):
        seen.update(ctx)
        return [{"name": "사용자 규칙", "ok": False, "detail": "예시"}]
    cli.register_rule_check("util", rule)
    v = cli.verify("util", "okestro-util", [item("a", "g1")], [], snap, CFG)
    assert v[-1]["name"] == "사용자 규칙" and seen["algo"] == "util" and seen["snap"] is snap
    assert len(cli.verify("milp", "okestro-milp", [item("a", "g1", sched="okestro-milp", algo="milp")], [], snap, CFG)) == 4


def test_report_counts_normal_registered_algorithms(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "RESULTS", str(tmp_path))
    monkeypatch.setattr(cli, "registry", lambda: {"alive": True, "algorithms": [{"key": "util"}, {"key": "milp"}, {"key": "priority"}]})
    monkeypatch.setattr(cli.kube, "now_iso", lambda: "2026-11-30T00:00:00Z")
    ok = [{"name": "노드 자원 용량 초과 없음", "ok": True}, {"name": "작업 제약 충족", "ok": True}]
    for algo, normal, where in (("util", True, "g1"), ("milp", False, "g2")):
        cli.save(f"{algo}.json", {"algorithm": algo, "name": algo, "run_id": f"{algo}-1", "normal": normal, "submitted": 1, "placed": 1,
                                  "seconds": 1.0, "compute_ms": 0.5, "checks": ok, "simulated": True,
                                  "items": [{"job": "a", "kind": "학습", "priority": 100, "node": where, "phase": "Running"}]})
    assert cli.report(None) == 0
    rep = json.loads((tmp_path / "report.json").read_text())
    assert rep["normal"] == ["util"] and rep["count"] == 1 and rep["verdict"] is True
    assert rep["distinct"] == 2
    assert "KWOK 가짜 노드" in capsys.readouterr().out
