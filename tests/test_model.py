# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
import pytest

from okestro_alloc.model import Node, Pod, Snapshot, State, cpu_milli, mem_bytes, quantity, tolerates

from cluster import CFG, node, pod


@pytest.mark.parametrize("q,expect", [("500m", 500), ("2", 2000), ("1.5", 1500), (4, 4000)])
def test_cpu_milli(q, expect):
    assert cpu_milli(q) == expect


@pytest.mark.parametrize("q,expect", [("1Gi", 2**30), ("64Mi", 64 * 2**20), ("1G", 10**9), ("1500", 1500), ("2k", 2000)])
def test_mem_bytes(q, expect):
    assert mem_bytes(q) == expect


@pytest.mark.parametrize("q,expect", [("1Ti", 2**40), ("1Pi", 2**50), ("1Ei", 2**60), ("1.5Gi", 3 * 2**29),
                                      ("1T", 10**12), ("1P", 10**15), ("2E", 2 * 10**18), ("1e3", 1000),
                                      ("12e6", 12 * 10**6), ("1500m", 1), (" 64Mi ", 64 * 2**20), (0, 0)])
def test_mem_bytes_suffixes_and_exponent(q, expect):
    assert mem_bytes(q) == expect


@pytest.mark.parametrize("q,expect", [("0.1", 100), ("1e-3", 1), ("250.4m", 250), (" 2 ", 2000), ("0", 0)])
def test_cpu_milli_fraction_and_exponent(q, expect):
    assert cpu_milli(q) == expect


@pytest.mark.parametrize("q", ["", "abc", "1Xi", "Gi", "-1", "-2Gi", "inf", "nan"])
def test_mem_bytes_rejects_invalid(q):
    with pytest.raises(ValueError, match="메모리 수량") as e:
        mem_bytes(q)
    assert repr(q) in str(e.value)


@pytest.mark.parametrize("q", ["", "two", "m", "-500m", "1.5x"])
def test_cpu_milli_rejects_invalid(q):
    with pytest.raises(ValueError, match="CPU 수량") as e:
        cpu_milli(q)
    assert repr(q) in str(e.value)


def test_quantity_by_resource():
    assert quantity("cpu", "250m") == 250
    assert quantity("memory", "1Ki") == 1024
    assert quantity("nvidia.com/gpu", "2") == 2


def test_node_accelerators_and_memory_label():
    n = Node(node("g1", gpu=2, npu=1, gpu_mem_mib=24564, product="RTX"), CFG)
    assert n.accel_total == 3
    assert n.accel("nvidia.com/gpu")["mem_mib"] == 24564
    assert n.accel("nvidia.com/gpu")["product"] == "RTX"
    assert n.accel("furiosa.ai/rngd")["product"] == "RNGD"       # 라벨이 없으면 기본 제품명
    assert n.alloc["cpu"] == 32000 and n.alloc["memory"] == 128 * 2**30


def test_pod_requests_and_attributes():
    p = Pod(pod("t", cpu="8", memory="64Gi", gpu=1, size=8, gpu_mem_gib=20, comm_group="pipe", comm_cost=3, order=2), CFG)
    assert p.req == {"cpu": 8000, "memory": 64 * 2**30, "nvidia.com/gpu": 1}
    assert p.accel_req == {"nvidia.com/gpu": 1}
    assert (p.size, p.gpu_mem_gib, p.comm_group, p.comm_cost, p.order) == (8.0, 20.0, "pipe", 3.0, 2)
    assert p.queue_key[0] == 2


def test_free_resources_subtract_running_pods():
    snap = Snapshot([node("g1", gpu=2)], [pod("a", gpu=1, node_name="g1"), pod("done", gpu=1, node_name="g1", phase="Succeeded")], CFG)
    st = State(snap)
    assert st.free["g1"]["nvidia.com/gpu"] == 1                  # 끝난 파드는 자원을 차지하지 않는다
    assert st.free["g1"]["cpu"] == 32000 - 4000


def test_static_conditions():
    snap = Snapshot([node("small", gpu=1, gpu_mem_mib=8192), node("down", gpu=1, ready=False),
                     node("tainted", gpu=1, taints=[{"key": "dedicated", "value": "x", "effect": "NoSchedule"}]), node("npu", npu=1)], [], CFG)
    st = State(snap)
    p = Pod(pod("t", gpu=1, gpu_mem_gib=16), CFG)
    why = {n.name: st.static_ok(p, n) for n in st.nodes}
    assert not why["small"][0] and "메모리 부족" in why["small"][1]
    assert not why["down"][0] and not why["tainted"][0] and not why["npu"][0]


def test_tolerations():
    t = {"key": "dedicated", "value": "x", "effect": "NoSchedule"}
    p = Pod(pod("t"), CFG)
    assert not tolerates(p, t)
    p.tolerations = [{"key": "dedicated", "operator": "Exists"}]
    assert tolerates(p, t)
    p.tolerations = [{"key": "dedicated", "value": "y", "effect": "NoSchedule"}]
    assert not tolerates(p, t)


def test_place_remove_and_util():
    snap = Snapshot([node("g1", cpu="10", memory="100Gi", gpu=2)], [], CFG)
    st = State(snap)
    n = st.nodes[0]
    p = Pod(pod("t", cpu="5", memory="50Gi", gpu=1), CFG)
    assert st.util(n, p.req) == {"accelerator": 0.5, "cpu": 0.5, "memory": 0.5}
    st.place(p, n)
    assert st.free["g1"]["nvidia.com/gpu"] == 1 and st.fits(p, n)[0]
    st.place(Pod(pod("u", cpu="5", memory="50Gi", gpu=1), CFG), n)
    assert not st.fits(p, n)[0]
    p.node = "g1"
    st.remove(p)
    assert st.free["g1"]["nvidia.com/gpu"] == 1
