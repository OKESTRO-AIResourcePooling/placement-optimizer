# placement-optimizer

AI반도체(GPU·NPU) 클러스터를 위한 **자원할당 스케줄러**와 **작업 배치·마이그레이션 계획 도구**입니다.
Kubernetes 다중 스케줄러 방식으로 동작하며, 작업마다 자원할당 알고리즘을 골라 노드에 배치합니다.

[![CI](https://github.com/OKESTRO-AIResourcePooling/placement-optimizer/actions/workflows/ci.yml/badge.svg)](https://github.com/OKESTRO-AIResourcePooling/placement-optimizer/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-LGPL--3.0-blue.svg)](COPYING.LESSER)
![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)

## 과제에서의 자리

「AI반도체 컴퓨팅 자원분해 및 자원풀링 기술 개발」 과제에서 자원 풀의 AI반도체를 작업에 나누어 주는 제어 평면의 할당 결정 부분입니다.

이 저장소는 과제 컨소시엄(주관 오케스트로 AGI와 참여기관)의 공동 연구개발 성과물입니다. 참여기관과 역할은 [조직 소개](https://github.com/OKESTRO-AIResourcePooling)에 정리되어 있습니다.

- **성능지표 「자원할당 알고리즘 종류」** (1단계 1종 이상, 2단계 3종 이상): 활용률 최대화·MILP 배치 최적화·우선순위 선점의 3종을 Kubernetes 스케줄러로 구현하고, 정상 할당 여부를 확인하는 시험 도구를 함께 둡니다.
- **LLM 학습·추론 작업 배치**: 작업 크기, 파이프라인 작업 간 통신 비용, GPU 메모리 제한을 함께 반영하는 혼합 정수 계획 배치.
- **이기종 AI반도체 간 마이그레이션**: 노드 유지보수 때의 대피 계획과 노드 간 사용률 재균형 계획.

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

## 2. 공인시험 재현 도구: 자원할당 알고리즘 종류 (`alloc_test`)

성능지표 「자원할당 알고리즘 종류」(1단계 1종 이상, 2단계 3종 이상)를 확인하는 시험 도구입니다.
같은 AI 작업 묶음을 알고리즘마다 실제 클러스터에 제출하고, 클러스터에 남은 배치 결과를 시험 도구가 kubectl로 직접 읽어 검증·비교한 뒤
정상 할당이 확인된 알고리즘 수로 판정합니다. 스케줄러(제품)와 시험 도구는 분리되어 있으며, 시험 도구는 작업을 제출하고 결과를 읽기만 합니다.

```bash
./alloc-algo-test.sh setup          # 최초 1회: OR-Tools 설치(선택), 시험 네임스페이스·우선순위 클래스 생성, 스케줄러 시작
./alloc-algo-test.sh check          # 클러스터 노드·AI반도체·작업 묶음·스케줄러 확인
./alloc-algo-test.sh algos          # 제어 평면에 등록된 자원할당 알고리즘
./alloc-algo-test.sh run util       # 활용률 최대화로 할당
./alloc-algo-test.sh run milp       # MILP 배치 최적화로 할당
./alloc-algo-test.sh run priority   # 우선순위 선점으로 할당 (우선순위가 높은 작업 추가 제출 포함)
./alloc-algo-test.sh report         # 비교·판정
```

시험용 작업 묶음(`conf/bundle.json`)은 학습 2개·추론 2개와, 우선순위 선점을 확인할 때 추가로 제출하는 추론 1개입니다.
작업은 Kubernetes Job으로 제출하며 컨테이너는 요청한 자원을 점유만 하는 `pause` 이미지입니다(할당 알고리즘 시험이므로 AI 연산은 하지 않습니다).

| 작업 | 유형 | 우선순위 | CPU | 메모리 | AI반도체 | GPU 메모리 | 작업 크기 | 통신 그룹 |
|---|---|---:|---:|---:|---|---:|---:|---|
| train-a | 학습 | 100 | 8 | 64Gi | GPU 1 | 20 GiB | 8 | - |
| train-b | 학습 | 100 | 8 | 48Gi | GPU 1 | 16 GiB | 6 | pipe-b |
| infer-a | 추론 | 1000 | 4 | 16Gi | GPU 1 | 8 GiB | 2 | pipe-b |
| infer-b | 추론 | 1000 | 4 | 16Gi | NPU 1 | - | 1 | - |
| infer-c (추가) | 추론 | 1000 | 4 | 16Gi | GPU 1 | 8 GiB | 2 | - |

알고리즘마다 아래 검증을 모두 통과하면 정상 할당으로 보고, 정상 할당이 확인된 알고리즘이 판정기준(1종) 이상이면 충족입니다.

| 검증 항목 | 내용 |
|---|---|
| 노드 자원 용량 초과 없음 | 모든 노드에서 배치된 파드의 요청 합계 ≤ 할당 가능량 (시험 도구가 클러스터 상태에서 다시 계산) |
| 작업 제약 충족 | 요청한 종류의 AI반도체가 있는 노드에 놓였고, GPU 메모리가 요구량 이상 |
| 선택한 알고리즘으로 배치됨 | 파드의 schedulerName과 스케줄러 결정 기록이 선택한 알고리즘과 같음 |
| 작업 전부 할당 | 제출한 작업 묶음이 모두 노드에 배치되어 실행 중 (우선순위 선점은 추가 작업 제출 전 묶음 기준) |

알고리즘별 규칙 검증은 이후 버전에서 공개할 예정이며, `alloc_test.cli.register_rule_check(알고리즘, 함수)`로 등록하는 같은 자리(확장 지점)에 들어갑니다.

- `run`은 시작할 때 시험 네임스페이스(`alloc-test`)의 이전 작업을 지웁니다. 마지막 `run`의 작업은 클러스터에 남아 있어 `kubectl get pods -n alloc-test -o wide`로 볼 수 있고, `clean`으로 지웁니다.
- 결과 파일: `results/{check,algos,util,milp,priority,report}.json` (경로는 `ALLOC_RESULTS`로 바꿀 수 있음).
- 요구 환경: Python 3.10 이상, kubectl(파드 바인딩·삭제, 네임스페이스·PriorityClass·ConfigMap 생성 권한). OR-Tools는 선택 사항이며, 외부망이 없는 서버는 `SKIP_ORTOOLS=1 ./alloc-algo-test.sh setup`으로 내장 해법을 씁니다.

실제 클러스터에 배치할 때 확인할 것:

| 항목 | 내용 |
|---|---|
| AI반도체 리소스 이름 | 디바이스 플러그인이 등록한 이름이 `conf/accelerators.json`과 같은지 (`kubectl describe node`의 Allocatable) |
| GPU 모델·메모리 라벨 | `nvidia.com/gpu.product`, `nvidia.com/gpu.memory`(MiB). 없으면 GPU 메모리 조건은 건너뛴다 |
| 작업 묶음 | 실제 GPU 수·메모리에 맞는지. `check`가 작업마다 놓을 수 있는 노드가 있는지 알려 준다 |
| 컨테이너 이미지 | 작업 노드에서 `registry.k8s.io/pause:3.10`을 받을 수 있는지 (외부망이 없으면 미리 넣어 둔다) |

### 리허설 (실제 AI반도체 서버 없이)

`dev/kwok-cluster.sh`가 [KWOK](https://github.com/kubernetes-sigs/kwok)으로 리허설용 클러스터를 만듭니다. kube-apiserver·etcd·컨트롤러는 실제 Kubernetes v1.35이고,
노드와 kubelet만 흉내 냅니다(`dev/nodes.yaml`: 제어 노드 1대, GPU·NPU 작업 노드 1대, GPU 2개 작업 노드 1대). 스케줄러와 시험 도구는 실제 클러스터와 같은 API로 동작합니다.

```bash
dev/kwok-cluster.sh up                       # kwokctl·kubectl 필요 (PATH 또는 dev/bin/)
dev/kwok-cluster.sh env > conf/env.local     # 시험 도구·스케줄러가 이 클러스터를 쓰게 한다
SKIP_ORTOOLS=1 ./alloc-algo-test.sh setup
./alloc-algo-test.sh all
./alloc-algo-test.sh clean && ./okestro-allocator stop && dev/kwok-cluster.sh down
```

리허설 클러스터에서 실행하면 `check`·`run`·`report` 출력에 "KWOK 가짜 노드 (리허설용 클러스터)" 표시가 붙습니다.
리허설에서는 알고리즘 3종 모두 정상 할당으로 판정되었습니다(가짜 노드 기준이며, 실제 AI반도체 서버에서 잰 값이 아닙니다).
`dev/kwok-stages.yaml`은 KWOK 기본 Stage(Apache-2.0)에서 Job 파드를 곧바로 완료 처리하는 단계만 뺀 것입니다.

## 3. LLM 작업 배치 계획 (`okestro_alloc.planning.milp_placement`)

LLM 학습·추론 작업을 GPU·NPU 노드에 배치할 때 작업 크기(필요 가속기 메모리·연산량), 같은 파이프라인 작업을 다른 노드에 둘 때 생기는 통신 비용,
노드별 메모리 한도와 동시 작업 슬롯을 함께 고려해 총비용(실행 비용 + 통신 비용)을 최소화하는 배치를 구합니다. 외부 솔버 없이 표준 라이브러리만 씁니다.

- 결정 변수는 작업 j를 노드 n에 두는 이진 변수, 제약은 각 작업 정확히 한 노드·노드별 메모리 합 ≤ 용량·동시 작업 수 ≤ 슬롯
- 실행 비용 = 연산량 × 노드 종류별 실행 비용 계수(느린 가속기일수록 큼), 통신 비용 = 같은 그룹인데 노드가 다른 작업 쌍마다 min(통신량) × 단가
- 해법: 메모리가 큰 작업부터 분기하는 분기한정법. 실행 비용 하한과 이미 확정된 쌍의 통신 비용으로 가지를 치고, 같은 그룹을 같은 노드에 모으는 first-fit-decreasing 초기해로 상계를 잡는다
- 탐색 노드 상한(`max_nodes`)을 넘으면 현재 최선해를 근사해로 돌려주고 `optimal=False`로 표시한다

```python
from okestro_alloc.planning import Job, Node, solve_placement

jobs = [Job("p0", 30000, 1.0, "pipe", 500), Job("p1", 30000, 1.0, "pipe", 500), Job("s0", 20000, 0.5)]
nodes = [Node("gpu-a", 96000, slots=4, cost_per_compute=1.0), Node("npu-c", 64000, slots=4, cost_per_compute=1.5)]
p = solve_placement(jobs, nodes, comm_rate=0.01)
print(p.assignment, p.cost, p.exec_cost, p.comm_cost, p.optimal)
```

## 4. 이기종 마이그레이션·대피·재균형 계획 (`okestro_alloc.planning.migration`)

노드 유지보수·장애 때 그 노드에서 실행 중인 인스턴스(학습·추론 작업)를 다른 노드로 옮기는 대피 계획과,
노드 간 가속기 사용률 편차를 줄이는 재균형 계획을 세웁니다.

- 인스턴스: 현재 가속기 종류, 필요 가속기 수·메모리, 실행 가능한 가속기 종류(GPU 전용 또는 GPU·NPU 모두 가능), 우선순위, 무중단(라이브) 이동 가능 여부
- 노드: 가속기 종류, 여유 가속기·메모리, 네트워크 영역(zone), 유지보수 여부
- 대피(`plan_evacuation`): 우선순위가 높고 큰 인스턴스부터 놓되 같은 종류 가속기 노드를 먼저, 그다음 같은 영역을 선호한다. 종류가 바뀌거나 라이브 이동이 안 되면 중단(cold) 이동으로 표시하고, 옮기지 못한 인스턴스는 `stranded`로 따로 보고한다
- 재균형(`plan_rebalance`): 사용률이 가장 높은 노드에서 가장 낮은 노드로 라이브 이동 가능한 작은 인스턴스부터 옮기며, 편차가 목표(`target_spread`) 이내가 되거나 최대 이동 수에 이르면 멈춘다

```python
from okestro_alloc.planning import Instance, NodeCapacity, plan_evacuation

inst = [Instance("i1", "n1", "gpu", 2, 40000, compatible=("gpu", "npu"), priority=0),
        Instance("i2", "n1", "gpu", 1, 20000, priority=1, live_capable=False)]
caps = [NodeCapacity("n1", "gpu", 0, 0, "z1"), NodeCapacity("n2", "gpu", 2, 60000, "z1"), NodeCapacity("n3", "npu", 4, 80000, "z2")]
plan = plan_evacuation(inst, caps, "n1")
for st in plan.steps:
    print(st.instance, st.src, "->", st.dst, st.mode, st.reason)
print(plan.summary())
```

### 명령행 도구

배치·대피·재균형 계획은 JSON 입력으로도 구할 수 있습니다(`examples/`에 입력 예). `pip install -e .` 뒤에는 `okestro-plan` 명령으로도 실행합니다.

```bash
python3 -m okestro_alloc.planning place     examples/place.json --text
python3 -m okestro_alloc.planning evacuate  examples/evacuate.json --text          # --node n2 로 대피 노드 지정
python3 -m okestro_alloc.planning rebalance examples/rebalance.json               # JSON 출력
```

```
이동 2건 (라이브 1, 중단 1, 종류 변경 0) · 옮기지 못함: i3
  i1: n1 -> n2 (live) same accelerator, same zone
  i2: n1 -> n4 (cold) same accelerator, remote zone
```

## 모듈

| 모듈 | 내용 |
|---|---|
| `okestro_alloc.model` | Kubernetes 자원 수량 해석, 노드·파드 보기, 여유 자원 계산, 공통 배치 조건 |
| `okestro_alloc.kube` | kubectl 호출 (조회, apply, Binding API, 이벤트) |
| `okestro_alloc.algorithms.util` | 활용률 최대화 가중 스코어링 |
| `okestro_alloc.algorithms.milp` | MILP 배치 최적화 (OR-Tools 또는 내장 분기한정법), 동점 해 정리 확장 지점 |
| `okestro_alloc.algorithms.priority` | 우선순위 기반 선점 |
| `okestro_alloc.allocator` | 다중 스케줄러 본체, 알고리즘 등록부(ConfigMap)와 생존 신호 |
| `okestro_alloc.planning.milp_placement` | LLM 작업 배치 분기한정 최적화 |
| `okestro_alloc.planning.migration` | 이기종 마이그레이션·대피·재균형 계획 |
| `okestro_alloc.planning.__main__` | 배치 계획 명령행 도구 (`okestro-plan`) |
| `alloc_test` | 공인시험 재현 도구 (자원할당 알고리즘 종류), 규칙 검증 확장 지점 |

## 프로그램 등록

2026년 한국저작권위원회 프로그램 등록(저작권자 오케스트로 AGI 주식회사)

| 등록 명칭 | 모듈 |
|---|---|
| AI반도체 자원분해·풀링용 혼합 정수 계획법(MILP) 기반 LLM 작업 배치 최적화 모듈 v2.0 | `okestro_alloc/planning/milp_placement.py` |
| AI반도체 자원분해·풀링용 이기종 AI반도체 간 인스턴스 마이그레이션 및 노드 유지보수 대피 계획 수립 모듈 v2.0 | `okestro_alloc/planning/migration.py` |

## 테스트

```bash
pip install -e ".[dev]"
pytest -q
```

테스트는 합성 클러스터 객체와 가짜 kubectl을 써서 Kubernetes 클러스터 없이 돌아갑니다. OR-Tools가 설치되어 있으면 OR-Tools 경로도 함께 확인합니다.

## 라이선스

[GNU LGPL v3.0 이상](COPYING.LESSER) (GPL v3.0 본문은 [COPYING](COPYING)).
과제의 공개 방침은 LGPL-3.0을 바탕으로 하고, 네트워크 서비스로 쓰는 구성 요소의 조건은 AGPL-3.0([LICENSES/AGPL-3.0-or-later.txt](LICENSES/AGPL-3.0-or-later.txt))으로 보완하는 것입니다.
이 저장소에는 네트워크 서비스로 동작하는 구성 요소가 없어 아래와 같이 적용합니다. 유료 서비스로 활용하려면 별도로 협의해 주세요.

| 파일 | 라이선스 |
|---|---|
| `okestro_alloc/`, `alloc_test/`, 셸 스크립트, `conf/`, `examples/`, `tests/`, `dev/kwok-cluster.sh`, `dev/nodes.yaml` | LGPL-3.0-or-later |
| `dev/kwok-stages.yaml` | KWOK 기본 Stage를 고친 것, Apache-2.0 ([LICENSES/Apache-2.0.txt](LICENSES/Apache-2.0.txt)) |

## 사사

이 소프트웨어는 2025년도 정부(과학기술정보통신부)의 재원으로 정보통신기획평가원의 지원을 받아 수행된 연구의 결과물입니다.
(RS-2025-02220502, AI반도체 컴퓨팅 자원분해 및 자원풀링 기술 개발)

---

**English.** Resource allocation for AI accelerator (GPU/NPU) clusters, developed in a Korean national R&D project on AI semiconductor resource disaggregation and pooling (IITP, RS-2025-02220502). It is a joint research and development result of the project consortium led by OKESTRO AGI.
(1) `okestro-allocator`, a Kubernetes multi-scheduler that selects an allocation algorithm by `schedulerName`: weighted utilization scoring, a MILP placement model (minimizing the per-accelerator load of the busiest node plus communication cost under CPU, memory, accelerator-count and GPU-memory constraints; OR-Tools or a built-in branch and bound), and priority-based preemption, with an algorithm registry in a ConfigMap.
(2) A certification test harness that submits the same job bundle per algorithm and verifies the resulting placements read back from the cluster, with a KWOK-based rehearsal cluster.
(3) Standard-library planners for LLM job placement (branch and bound over memory, slot and communication costs) and for heterogeneous migration, node-maintenance evacuation and utilization rebalancing.
