# Agent Foundry Advanced

[English](README.md) · [명령어와 설정](docs/commands.md) · [쿼터 모니터](docs/quota.md) · [검증 설계](DESIGN.md)

평소에는 Codex가 혼자 작업합니다. 서로 의존하지 않는 조사, 독립 검토, 다량 이미지 생성, 파일별 분업이 필요할 때만 다른 도구를 같이 씁니다. **남은 한도로 계정이나 작업자를 바꾸지 않습니다.** [Dominic-DK의 Agent Foundry](https://github.com/Dominic-DK/agent-foundry)를 바탕으로 만든 공개 포크입니다.

## 계정 없이 먼저 확인하기

Python 3.10 이상과 Git이 필요합니다. 상위 프로젝트와 파이썬 모듈 이름이 같아서 별도 가상환경을 권합니다. 아래 명령은 모델을 호출하지 않습니다.

```sh
git clone https://github.com/rjrlwksp-droid/agent-foundry-advanced.git
cd agent-foundry-advanced
python -m pip install .
afa route "이 오류를 설명해줘"
afa route "서로 다른 포스터 이미지 8장 만들어줘"
afa run "[외감] 이 설계의 빈틈을 찾아줘" --dry-run
afa quota --demo --serve --lang ko
```

설치하지 않고 저장소 안에서 `afa` 대신 `python -m agent_foundry`를 써도 됩니다. 마지막 명령은 대시보드와 작은 위젯의 로컬 주소 두 개를 출력합니다. Ctrl+C로 종료하세요.

![가상 프로필로 보는 한도 대시보드](docs/images/quota-ko.png)

## 어떤 프롬프트를 어떻게 처리하나

| 요청 예시 | 처리 방식 |
| --- | --- |
| “이 함수 설명해줘”, “같은 인물로 연결되는 장면 그려줘” | Codex 단독. 단계를 순서대로 진행해야 하거나 같은 상태를 유지하는 작업에 적합합니다. |
| `[단독] 설정 파일 수정해줘` | Codex만 씁니다. CLI에서 직접 파일 수정까지 허용하려면 `--write`를 붙입니다. |
| `[병렬] 두 가지 설계의 장단점을 조사해줘` | Codex와 Antigravity가 각자 답합니다. 두 답변 파일을 모두 남깁니다. |
| `[외감] 이 설계의 허점을 검토해줘` | Codex와 독립 검토자 Carbon이 따로 검토합니다. Carbon이 없으면 중단합니다. |
| `[이미지] 서로 다른 포스터 8장 만들어줘` | 홀수는 GPT Image, 짝수는 Nano Banana 3에 요청합니다. 한쪽이 실패하면 해당 줄의 남은 작업을 보류합니다. |
| `--owned`로 나눈 코드 작업 | Foundry가 작업 디렉터리를 분리하고 검토와 통합 테스트를 거친 패치를 내보냅니다. |

명시적인 태그가 없으면 일반 작업은 단독으로 분류합니다. 독립 이미지 요청은 기본 4장부터 나눕니다. 태그를 붙이거나 `--mode solo|parallel|review|images` 중 하나를 지정할 수 있습니다. 자연어 판별은 규칙 기반이라 중요한 작업은 `afa route`로 먼저 확인하세요.

**적용 범위**는 이 CLI와 [선택 설치용 스킬](skills/agent-foundry-advanced/SKILL.md)입니다. 기존 Codex 앱이나 일반 채팅의 입력을 가로채지 않습니다.

## 실제로 실행하기

[공식 Codex CLI](https://learn.chatgpt.com/docs/non-interactive-mode)에 로그인하세요. 병렬·외감·이미지 분할에는 [공식 Antigravity CLI](https://antigravity.google/docs/cli/headless/)도 필요합니다. `afa doctor`로 사용 가능한 CLI와 모델을 확인할 수 있습니다.

```sh
afa run "코드에서 설정을 읽는 부분을 설명해줘"
afa run "[병렬] 오프라인 검색을 구현할 방법 두 가지를 비교해줘" --allow-external
afa run "[외감] 파서에서 누락된 예외를 찾아줘" --context head --allow-external
afa run "두 색만 쓰는 인쇄 포스터 스타일" --mode images --items examples/briefs.json --allow-external
```

다른 서비스로 보낼 때만 `--allow-external`을 명시합니다. 기본 병렬 검토는 프롬프트만 보냅니다. `--context head`를 붙이면 현재 커밋의 추적 파일 전체를 검토자에게 제공합니다. 공유가 허용된 저장소인지 먼저 확인하세요. 결과에 `REVIEW`가 뜨면 두 답변이나 생성된 이미지를 직접 비교하세요. PNG의 크기와 해시는 검사하지만 실제 이미지 엔진 버전과 미적 완성도까지 확인할 수는 없습니다.

## 코드 변경 검증

```sh
afa plan "두 모듈을 분리해서 정리해줘" --owned src/parser --owned src/format --out ../plan.json
afa check ../plan.json --json
afa run ../plan.json --dry-run
```

실행에는 별도 [llm-assemble](https://github.com/Dominic-DK/llm-assemble)과 저장소 밖에 둔 검증 정책이 필요합니다. [실제 명령과 예제](docs/commands.md#scoped-code-candidates)를 참고하세요. 각 작업자에게 전용 복사본을 주고 검토자는 최종 통합 상태를 봅니다. 변경된 모든 파일에 검토 증거가 있어야 하고 지정한 검사가 모두 성공해야 `changes.patch`를 만듭니다. `afa verify`로 원본 커밋과 검증 자료가 그대로인지 재확인할 수 있습니다. 자동 병합과 계정 전환은 없습니다.

## 쿼터 확인

- `afa quota --lang ko`로 터미널에서 한 번 조회합니다.
- `afa quota --serve --lang ko`로 로컬 웹 대시보드와 작은 위젯을 엽니다.
- `afa quota --widget --lang ko`는 Tk가 설치된 데스크톱에서 항상 위에 표시되는 작은 창을 엽니다.
- [설정 예제](examples/settings.json)를 별도 위치로 복사한 뒤 `--config`로 지정하면 프로필 개수, 별칭, 실행 경로와 갱신 간격을 바꿀 수 있습니다. [WSL과 추가 프로필](docs/quota.md#multiple-environments)도 지원합니다.

초기화 시각은 이 기기의 시간대에 맞춥니다. 하루 기준은 남은 주간 한도를 남은 일수로 나눈 참고값입니다. 로그인 정보와 설정은 공식 도구에서 관리합니다. 모니터는 읽기만 하며 계정을 전환하거나 한도 초기화 기능을 실행하지 않습니다.

[원저자와 기여 내역](CONTRIBUTORS.md) · [검증 범위](docs/testing.md)
