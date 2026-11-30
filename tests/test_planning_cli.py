# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
import json
import os

from okestro_alloc.planning.__main__ import main

EX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")


def run(capsys, *argv):
    code = main(list(argv))
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def test_place_json(capsys):
    code, out, _ = run(capsys, "place", os.path.join(EX, "place.json"))
    r = json.loads(out)
    assert code == 0 and r["optimal"] and len({r["assignment"][f"pipe-{i}"] for i in range(3)}) == 1
    assert abs(r["cost"] - (r["exec_cost"] + r["comm_cost"])) < 1e-6


def test_evacuate_text_and_override(capsys, tmp_path):
    code, out, _ = run(capsys, "evacuate", os.path.join(EX, "evacuate.json"), "--text")
    assert code == 0 and "옮기지 못함: i3" in out and "i1: n1 -> n2 (live)" in out
    doc = json.load(open(os.path.join(EX, "evacuate.json"), encoding="utf-8"))
    doc.pop("evacuate")
    p = tmp_path / "e.json"
    p.write_text(json.dumps(doc))
    assert run(capsys, "evacuate", str(p))[0] == 2                     # 대피 노드 없음
    code, out, _ = run(capsys, "evacuate", str(p), "--node", "n2")
    assert code == 0 and json.loads(out)["evacuate"] == "n2"


def test_rebalance_json(capsys):
    code, out, _ = run(capsys, "rebalance", os.path.join(EX, "rebalance.json"))
    r = json.loads(out)
    assert code == 0 and r["summary"]["moves"] == 2 and r["steps"][0]["reason"] == "rebalance 100% vs 0%"


def test_bad_input_reports_field(capsys, tmp_path):
    p = tmp_path / "bad.json"
    p.write_text(json.dumps({"jobs": [{"name": "x", "mem": 1}], "nodes": []}))
    code, _, err = run(capsys, "place", str(p))
    assert code == 2 and "jobs[0]" in err
