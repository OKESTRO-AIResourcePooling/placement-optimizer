# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
"""시험항목 4 시험 도구: 자원할당 알고리즘 종류 확인.

제품(okestro_alloc, 제어 평면 자원할당 스케줄러)과 분리된 시험용 프로그램이다.
작업을 제출하고, 클러스터에 남은 실제 배치 결과를 kubectl로 읽어 검증·비교·판정한다. 배치 자체는 하지 않는다.
"""
VERSION = "2.0.0"
