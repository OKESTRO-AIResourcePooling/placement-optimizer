#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2025-2026 OKESTRO AGI Co., Ltd. (오케스트로 AGI 주식회사)
#
# 시험항목 4. 자원할당 알고리즘 종류
#   Kubernetes 제어 평면의 자원할당 스케줄러(okestro-allocator)에 등록된 알고리즘으로 같은 AI 작업 묶음을
#   클러스터의 AI반도체(GPU·NPU)에 할당하고, 배치 결과를 검증·비교하여 정상 할당이 확인된 알고리즘 수를 판정한다.
#
# 사용법
#   ./alloc-algo-test.sh setup                     실행 환경 구성 (MILP 솔버 설치, 시험 네임스페이스·우선순위 클래스, 스케줄러 시작. 최초 1회)
#   ./alloc-algo-test.sh check                     클러스터 노드·AI반도체·시험용 작업 묶음·스케줄러 확인
#   ./alloc-algo-test.sh algos                     제어 평면에 등록된 자원할당 알고리즘 확인
#   ./alloc-algo-test.sh run util|milp|priority    해당 알고리즘으로 작업 묶음 할당·검증
#   ./alloc-algo-test.sh report                    알고리즘별 결과 비교 및 판정
#   ./alloc-algo-test.sh all                       check → algos → run util → run milp → run priority → report 일괄 실행
#   ./alloc-algo-test.sh clean                     시험 작업과 결과 파일 삭제
set -euo pipefail

cd "$(dirname "$0")"
[ -f conf/env.local ] && . conf/env.local      # 리허설용 KUBECONFIG·PATH 등 (있을 때만, 저장소에는 넣지 않음)
PY=./.venv/bin/python
[ -x "$PY" ] || PY=python3

usage() { sed -n '9,16p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }

# ---------------------------------------------------------------- 실행 환경
#   Ubuntu 에서 venv 모듈이 없으면: sudo apt install -y python3-venv
#   외부망이 없는 서버는 OR-Tools 없이도 동작한다(같은 MILP 모델을 내장 분기한정법으로 푼다). 이때는 SKIP_ORTOOLS=1 로 실행.
setup() {
  if [ "${SKIP_ORTOOLS:-0}" != "1" ]; then
    python3 -m venv .venv
    ./.venv/bin/pip install -q --upgrade pip
    ./.venv/bin/pip install -q "ortools>=9.8" || echo "[setup] OR-Tools 설치 실패 → 내장 MILP 해법을 사용합니다"
    PY=./.venv/bin/python
  fi
  "$PY" - <<'PYEOF'
import sys
try:
    import ortools
    print("Python", sys.version.split()[0], "| OR-Tools", ortools.__version__)
except ImportError:
    print("Python", sys.version.split()[0], "| OR-Tools 없음 (내장 MILP 해법 사용)")
PYEOF
  kubectl version 2>/dev/null | sed 's/^/  /' || { echo "[setup] kubectl 로 클러스터에 접속할 수 없습니다"; exit 1; }
  "$PY" -m alloc_test prepare
  ./okestro-allocator restart
  echo "[setup] 완료"
}

case "${1:-}" in
  setup)    setup ;;
  check)    "$PY" -m alloc_test check ;;
  algos)    "$PY" -m alloc_test algos ;;
  run)      "$PY" -m alloc_test run "${2:-}" ;;
  report)   "$PY" -m alloc_test report ;;
  all)
    "$PY" -m alloc_test check
    "$PY" -m alloc_test algos
    "$PY" -m alloc_test run util
    "$PY" -m alloc_test run milp
    "$PY" -m alloc_test run priority
    "$PY" -m alloc_test report ;;
  clean)    "$PY" -m alloc_test clean ;;
  *) usage ;;
esac
