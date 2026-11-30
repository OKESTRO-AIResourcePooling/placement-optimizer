# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
from okestro_alloc.planning import Instance, NodeCapacity, plan_evacuation, plan_rebalance


def cluster():
    inst = [Instance("i1", "n1", "gpu", 2, 40000, ("gpu", "npu"), 0), Instance("i2", "n1", "gpu", 1, 20000, (), 1, live_capable=False),
            Instance("i3", "n1", "gpu", 4, 80000, (), 2), Instance("other", "n2", "gpu", 1, 1000)]
    caps = [NodeCapacity("n1", "gpu", 0, 0, "z1"), NodeCapacity("n2", "gpu", 2, 60000, "z1"), NodeCapacity("n3", "npu", 4, 80000, "z2"),
            NodeCapacity("n4", "gpu", 1, 30000, "z2")]
    return inst, caps


def test_evacuation_plan():
    inst, caps = cluster()
    plan = plan_evacuation(inst, caps, "n1")
    s = plan.summary()
    assert s["stranded"] == ["i3"] and s["moves"] == 2
    step = {st.instance: st for st in plan.steps}
    assert step["i1"].dst == "n2" and step["i1"].mode == "live" and "same zone" in step["i1"].reason      # 같은 종류·같은 영역 우선
    assert step["i2"].mode == "cold" and plan.downtime_instances == 1                                      # 라이브 이동 불가
    assert [st.instance for st in plan.steps] == ["i1", "i2"]                                              # 우선순위 순
    assert all(st.src == "n1" for st in plan.steps)


def test_evacuation_changes_kind_when_same_kind_full():
    inst = [Instance("a", "n1", "gpu", 2, 1000, ("gpu", "npu"), 0)]
    caps = [NodeCapacity("n1", "gpu", 0, 0), NodeCapacity("n2", "gpu", 1, 10**6), NodeCapacity("n3", "npu", 2, 10**6)]
    (st,) = plan_evacuation(inst, caps, "n1").steps
    assert st.dst == "n3" and st.kind_change and st.mode == "cold"


def test_evacuation_does_not_touch_input_capacity():
    inst, caps = cluster()
    plan_evacuation(inst, caps, "n1")
    assert caps[1].accel_free == 2 and not caps[0].maintenance


def test_rebalance_moves_from_busiest_to_idlest():
    inst = [Instance(f"j{i}", "h1", "gpu", 1, 10000, (), 1) for i in range(4)]
    rb = plan_rebalance(inst, [NodeCapacity("h1", "gpu", 0, 10000), NodeCapacity("h2", "gpu", 4, 100000)], {"h1": 4, "h2": 4})
    assert 1 <= len(rb.steps) <= 2 and all(st.src == "h1" and st.dst == "h2" and st.mode == "live" for st in rb.steps)


def test_rebalance_stops_within_target_spread():
    inst = [Instance("a", "h1", "gpu", 1, 100)]
    rb = plan_rebalance(inst, [NodeCapacity("h1", "gpu", 3, 1000), NodeCapacity("h2", "gpu", 4, 1000)], {"h1": 4, "h2": 4}, target_spread=0.3)
    assert rb.steps == []


def test_rebalance_keeps_input_and_reports_pre_move_utilization():
    inst = [Instance(f"j{i}", "h1", "gpu", 1, 10000, (), 1) for i in range(4)]
    rb = plan_rebalance(inst, [NodeCapacity("h1", "gpu", 0, 10000), NodeCapacity("h2", "gpu", 4, 100000)], {"h1": 4, "h2": 4})
    assert [i.node for i in inst] == ["h1"] * 4                    # 입력 인스턴스는 그대로
    assert [st.reason for st in rb.steps] == ["rebalance 100% vs 0%", "rebalance 75% vs 25%"]
