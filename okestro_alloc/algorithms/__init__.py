# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""제어 평면이 지원하는 자원할당 알고리즘 등록부.

알고리즘 모듈은 KEY(실행 이름), NAME, SCHEDULER(schedulerName), SUMMARY 와
schedule(state, pods, cfg) -> Plan 을 가진다. 준비 작업이 필요하면 warmup() 을 둔다.
"""
from . import milp, priority, util

ALGORITHMS = [util, milp, priority]
BY_KEY = {a.KEY: a for a in ALGORITHMS}
BY_SCHEDULER = {a.SCHEDULER: a for a in ALGORITHMS}


def warmup():
    """알고리즘별 준비 작업(솔버 불러오기 등). {알고리즘 키: 설명}"""
    return {a.KEY: a.warmup() for a in ALGORITHMS if hasattr(a, "warmup")}


def registry(extra=None):
    extra = extra or {}
    return [dict({"key": a.KEY, "name": a.NAME, "scheduler": a.SCHEDULER, "summary": a.SUMMARY}, **({"solver": extra[a.KEY]} if a.KEY in extra else {})) for a in ALGORITHMS]
