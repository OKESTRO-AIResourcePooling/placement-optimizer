# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""kubectl 호출 계층: 가짜 kubectl(인자와 표준 입력을 기록하는 스크립트)로 확인한다."""
import json
import os
import stat

import pytest

from okestro_alloc import kube


@pytest.fixture
def fake_kubectl(tmp_path, monkeypatch):
    log = tmp_path / "calls.jsonl"
    script = tmp_path / "kubectl"
    script.write_text(f"""#!/usr/bin/env python3
import json, sys
data = sys.stdin.read() if not sys.stdin.isatty() else ""
with open({str(log)!r}, "a") as f:
    f.write(json.dumps({{"args": sys.argv[1:], "stdin": data}}) + "\\n")
if sys.argv[1:3] == ["get", "nodes"]:
    print(json.dumps({{"items": [{{"metadata": {{"name": "n1"}}}}]}}))
elif sys.argv[1:2] == ["get"] and "missing" in sys.argv:
    sys.stderr.write("NotFound"); sys.exit(1)
""")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(kube, "KUBECTL", str(script))
    return lambda: [json.loads(x) for x in log.read_text().splitlines()]


def test_get_parses_json(fake_kubectl):
    assert kube.nodes() == [{"metadata": {"name": "n1"}}]
    assert fake_kubectl()[0]["args"] == ["get", "nodes", "-o", "json"]


def test_get_or_none_on_missing(fake_kubectl):
    assert kube.get_or_none(["configmap", "missing"]) is None


def test_bind_uses_binding_api(fake_kubectl):
    kube.bind("ns1", "p1", "n2")
    call = fake_kubectl()[-1]
    assert call["args"][:3] == ["create", "--raw", "/api/v1/namespaces/ns1/pods/p1/binding"]
    body = json.loads(call["stdin"])
    assert body["kind"] == "Binding" and body["target"]["name"] == "n2"


def test_apply_wraps_list(fake_kubectl):
    kube.apply([{"kind": "Namespace", "metadata": {"name": "a"}}, {"kind": "Namespace", "metadata": {"name": "b"}}])
    doc = json.loads(fake_kubectl()[-1]["stdin"])
    assert doc["kind"] == "List" and len(doc["items"]) == 2


def test_missing_kubectl_raises(monkeypatch):
    monkeypatch.setattr(kube, "KUBECTL", os.path.join(os.sep, "nonexistent", "kubectl"))
    with pytest.raises(kube.KubeError):
        kube.nodes()
