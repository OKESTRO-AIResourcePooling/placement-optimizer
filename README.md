# placement-optimizer

AI반도체(GPU·NPU) 클러스터를 위한 **자원할당 스케줄러**와 **작업 배치·마이그레이션 계획 도구**입니다.
Kubernetes 다중 스케줄러 방식으로 동작하며, 작업마다 자원할당 알고리즘을 골라 노드에 배치합니다.

[![CI](https://github.com/OKESTRO-AIResourcePooling/placement-optimizer/actions/workflows/ci.yml/badge.svg)](https://github.com/OKESTRO-AIResourcePooling/placement-optimizer/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-LGPL--3.0-blue.svg)](COPYING.LESSER)
![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)

## 1. 자원할당 스케줄러 (`okestro_alloc`)

Kubernetes 다중 스케줄러 방식입니다. 작업(파드)의 `spec.schedulerName`으로 알고리즘을 고르면, 스케줄러가 대기 파드를 찾아
노드를 정하고 Binding API로 배치합니다.

| 알고리즘 | schedulerName | 할당 방식 |
|---|---|---|
| 활용률 최대화 (가중 스코어링) | `okestro-util` | 작업을 제출 순서대로 하나씩, 배치 후 사용률 점수가 가장 높은 노드에 놓는다. 점수 = 100 × (0.6 × AI반도체 사용률 + 0.2 × CPU 사용률 + 0.2 × 메모리 사용률) |
| MILP 기반 배치 최적화 | `okestro-milp` | 묶음 전체를 한 번에 푼다. 최소화: 가장 바쁜 노드의 AI반도체 1개당 작업 부하 + 통신 비용. 제약: 노드 CPU·메모리·AI반도체 수, GPU 메모리 제한. OR-Tools가 없으면 같은 모델을 내장 분기한정법으로 푼다 |
| 우선순위 기반 선점 | `okestro-priority` | 우선순위가 높은 작업부터 여유가 가장 많은 노드에 놓는다. 자원이 없으면 우선순위가 가장 낮은(같으면 가장 나중에 제출된) 작업을 내보내고 그 자리에 놓는다 |

1. 스케줄러는 시작할 때 지원 알고리즘을 ConfigMap `okestro-system/okestro-allocator`에 등록하고 5초마다 생존 신호를 갱신한다.
2. 0.5초마다 자기 schedulerName이 붙은 대기 파드를 찾는다. 묶음(`alloc.okestro.io/bundle`)으로 제출된 작업은 묶음이 다 모인 뒤 함께 계산한다.
3. 모든 알고리즘에 공통인 배치 조건(노드 Ready·테인트·노드 선택자, CPU·메모리·AI반도체 여유, GPU 메모리)을 먼저 거른다.
4. 결정한 노드에 Binding API로 배치하고, 결정 내용(규칙, 점수 또는 목적함수 값, 솔버)을 파드 어노테이션 `alloc.okestro.io/decision`과 이벤트로 남긴다. 선점한 작업에는 `Preempted` 이벤트를 남긴다.

작업 속성은 파드 어노테이션으로 줍니다: `alloc.okestro.io/size`(작업 크기), `gpu-mem-gib`(필요 GPU 메모리), `comm-group`·`comm-cost`(통신 그룹·비용), `order`(제출 순서), `bundle-size`(묶음 크기).
AI반도체로 취급할 확장 리소스 이름과 GPU 모델·메모리 라벨, 스코어링 가중치는 `conf/accelerators.json`에 둡니다(기본값 `nvidia.com/gpu`, `furiosa.ai/rngd`).

```bash
pip install -e ".[milp]"          # OR-Tools (선택). 없으면 내장 분기한정법
./okestro-allocator start         # 백그라운드 실행 (로그 logs/allocator.log, 결정 기록 logs/decisions.jsonl)
./okestro-allocator status
./okestro-allocator stop
```

MILP 모델에서 최적해가 여러 개일 때 하나를 고르는 함수는 `okestro_alloc.algorithms.milp.set_tie_break(fn)`으로 넘길 수 있습니다.
기본값은 없으며 솔버가 준 최적해를 그대로 씁니다. 이 단계의 기능은 이후 버전에서 공개할 예정이며 같은 자리(확장 지점)에 들어갑니다.

## 테스트

```bash
pip install -e ".[dev]"
pytest -q
```

테스트는 합성 클러스터 객체와 가짜 kubectl을 써서 Kubernetes 클러스터 없이 돌아갑니다. OR-Tools가 설치되어 있으면 OR-Tools 경로도 함께 확인합니다.

## 라이선스

[GNU LGPL v3.0 이상](COPYING.LESSER) (GPL v3.0 본문은 [COPYING](COPYING)).

## 사사

이 소프트웨어는 2025년도 정부(과학기술정보통신부)의 재원으로 정보통신기획평가원의 지원을 받아 수행된 연구의 결과물입니다.
(RS-2025-02220502, AI반도체 컴퓨팅 자원분해 및 자원풀링 기술 개발)
