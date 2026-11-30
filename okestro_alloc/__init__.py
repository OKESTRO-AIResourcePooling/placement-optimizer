# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""오케스트로 자원할당 스케줄러와 배치 계획 도구.

Kubernetes 제어 평면에서 스케줄러 이름(spec.schedulerName)으로 자원할당 알고리즘을 고른 파드를 받아
AI반도체(GPU·NPU) 노드에 배치한다.
"""
VERSION = "2.0.0"
COMPONENT = "okestro-allocator"
SYSTEM_NS = "okestro-system"
REGISTRY_CM = "okestro-allocator"
PREFIX = "alloc.okestro.io/"          # 라벨·어노테이션 접두어
