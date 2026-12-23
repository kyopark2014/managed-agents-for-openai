# Bedrock Managed Agents for OpenAI (BMA)

로컬 Web UI + **Amazon Bedrock Managed Agents for OpenAI** 연동 프로젝트입니다.  
UI는 FastAPI + React 셸을 구성하고, Agent 루프는 AWS가 운영하는 OpenAI Codex harness(BMA)로 실행합니다.  
구조는 `../claude-managed-agent`와 동일하고, 백엔드만 OpenAI BMA REST(`bedrock-mantle`)로 바꿉니다.

### 왜 이 구성을 쓰나요?

긴 다단계 에이전트 작업에서 **루프·재시도·컨텍스트 압축**을 직접 짜고 운영하는 비용이 큽니다. BMA를 쓰면 앱은 UI·권한·Skill/MCP 연결에 집중하고, 실행은 Bedrock에 맡길 수 있습니다.

- **운영 부담 감소** — agent loop·세션 스토어를 직접 유지하지 않아도 됨
- **OpenAI에 맞춘 실행** — Codex harness + OpenAI 모델
- **AWS 통제 유지** — SigV4 + IAM, 도구는 고객 계정/호스트에서 실행
- **로컬 UI + 매니지드 백엔드** — Skill/MCP 선택 UI는 로컬, 실행만 BMA 세션
- **Self-hosted / AgentCore** — `codex exec-server` 또는 AgentCore Runtime

> Public Preview. API·기능이 변경될 수 있습니다.

공식 문서: [Managed Agents for OpenAI](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai.html)

## 이 프로젝트 아키텍처

```text
Browser (React :8501)
    │  REST + SSE (/api/...)
    ▼
FastAPI (application/server.py)   ← 로컬
    │  chat → bma_agent.run_managed_session
    ▼
Bedrock Managed Agents for OpenAI (bedrock-mantle)
    │  agent loop / session / model
    ▼
Self-hosted workspace + codex exec-server
    (또는 AgentCore Runtime)
```

| 구분 | 경로 | 역할 |
|------|------|------|
| Web UI | `application/web/`, `application/server.py` | Task·Chat·설정, SSE 스트리밍 |
| Agent | `application/bma_agent.py` | BMA 세션 생성·이벤트·exec-server |
| 설치 | `installer.py` / `uninstaller.py` | IAM role + workspace + `config.json` |
| Skills / MCP | `application/skills/`, `mcp.list` | 프롬프트 주입 + workspace capability dir / STDIO MCP |

## 빠른 시작

### 1. 의존성

```bash
cd managed-agents-for-openai
pip install -r requirements.txt
```

| 항목 | 요구사항 |
|------|----------|
| Python | 3.11+ (로컬 UI / installer) |
| Node.js | 20+ (`application/web` 빌드) |
| AWS | 자격 증명 + BMA preview 접근. 기본 리전 `us-east-1` |
| Codex CLI | **≥ 0.154.0** (`codex exec-server`) — self-hosted 툴 실행에 **필수** |

`requirements.txt`는 FastAPI·uvicorn·boto3·requests 등 Python 패키지만 포함합니다.  
Codex는 별도 CLI이며, BMA가 실행 환경에 붙을 때 `codex exec-server`로 SigV4 direct 연결을 합니다.

#### Codex CLI 설치 / 업그레이드

0.154.0 미만(예: 0.136.0)이면 `--remote-transport` / `--aws-sigv4`가 없어 exec-server가 바로 실패하고, 턴이 멈추거나 timeout 납니다.

```bash
# 버전 확인
codex --version
# 기대: codex-cli 0.154.0 이상

# 업그레이드 (택1)
npm install -g @openai/codex@latest
# 또는 고정 버전
npm install -g @openai/codex@0.154.0
# 또는 공식 설치 스크립트
curl -fsSL https://chatgpt.com/codex/install.sh | sh
```

설치 후 경로를 config에 맞춥니다.

```bash
which codex
export BMA_CODEX_PATH="$(which codex)"   # installer 전에 설정하거나
# installer 이후 application/config.json 의 bma_codex_path 를 동일 경로로 수정
```

macOS Apple Silicon / Linux x86-64 / AgentCore(Linux ARM64)용 바이너리가 다릅니다.  
AgentCore Runtime 이미지에는 **Linux ARM64** Codex를 넣습니다. (AWS 문서 [prerequisites](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-prerequisites.html))

### 2. 설치 (IAM + workspace)

```bash
python installer.py
# 선택: export BMA_CODEX_PATH=/path/to/codex
```

수행 내용:

1. `BedrockManagedAgentsPreviewInferenceServiceRole` IAM 역할 생성  
   - trust: `bedrock-mantle.amazonaws.com` + 로컬 AssumeRole  
   - 추론·세션 API·`RegisterEnvironment` / `ConnectEnvironment` / `PassRole`
2. `application/workspace` (+ skills) 준비, `agent-skills`에서 skill 동기화(있으면)
3. `application/config.json`에 role ARN·endpoint·workspace·codex 경로 기록

> BMA API는 SigV4(`bedrock-mantle`)로 호출합니다. installer가 만든 role을 로컬에서 AssumeRole 한 뒤 세션을 엽니다.

### 3. 로컬 UI 실행

```bash
./run_local.sh
# 또는
cd application/web && npm install && npm run build && cd ../..
uvicorn application.server:app --host 0.0.0.0 --port 8501
```

브라우저: [http://localhost:8501](http://localhost:8501)

- localhost에서는 User ID만 입력 (`local_auth_bypass`)
- 채팅은 로컬 SQLite에 저장, 추론·툴은 BMA 세션(+ exec-server)에서 실행
- Codex &lt; 0.154이면 세션은 열릴 수 있어도 **툴/커맨드 실행은 실패**합니다

### 4. CLI 스모크 테스트

```bash
python bma_agent.py "Hello, how can you help me?"
```

### 5. 삭제

```bash
python uninstaller.py --yes
```

## 설정 (`application/config.json`)

| 키 | 설명 |
|----|------|
| `region` | AWS 리전 (기본 `us-east-1`) |
| `bma_endpoint` | `https://bedrock-mantle.{region}.api.aws` |
| `bma_role_arn` / `bma_api_role_arn` | 세션 `role_arn` + API AssumeRole |
| `bma_environment_type` | `self_hosted`(기본) 또는 `aws_bedrock_agentcore` ([전환 방법](#agentcore-runtime으로-바꾸기)) |
| `bma_workspace_directory` | workspace 절대 경로 (Runtime 모드면 컨테이너 안 경로) |
| `bma_capability_directories` | Skills 등 capability 경로 목록 |
| `bma_codex_path` | self-hosted용 `codex` 바이너리 경로 |
| `bma_runtime_arn` | AgentCore 사용 시 Runtime ARN (`aws_bedrock_agentcore` 필수) |
| `bma_runtime_qualifier` | Runtime qualifier (기본 `DEFAULT`) |
| `bma_mcp_servers` | STDIO MCP 서버 정의 배열 |
| `default_model` | UI 기본 모델 표시명 (`GPT 6.1 Sol`) |
| `local_auth_bypass` | 로컬 User ID 로그인 허용 |

호출 흐름: UI → `chat.run_agent` → `bma_agent.run_managed_session`.

| 바꾸고 싶은 것 | 고칠 곳 |
|---|---|
| 모델 | `MODEL_MAP` (`application/bma_agent.py`) |
| Skill | `application/skills/<name>/SKILL.md` + `skills.list` |
| MCP | `bma_mcp_servers` in `config.json` + `mcp.list` |

## BMA 개념 요약 (문서)

## 아키텍처 (서비스)

```text
Application (scripts / SDK / UI)
    │  SigV4 → bedrock-mantle (POST/GET /openai/v1/agents/sessions...)
    ▼
Bedrock Managed Agents for OpenAI
    │  agent loop / session / context / model inference
    ▼
Execution environment (customer-provided)
    │  codex exec-server (outbound HTTPS/WebSocket)
    ▼
Tools: bash / files / Skills / STDIO MCP
```

| 구분 | 역할 |
|------|------|
| BMA 서비스 | 대화·모델 호출·턴 오케스트레이션 (Bedrock) |
| Session role | BMA가 assume하는 IAM 역할 (추론·AgentCore 연동) |
| Exec server | `codex exec-server` — 실행 환경 ↔ BMA 연결 |
| Workspace | 파일·Skills·로컬 툴이 있는 작업 디렉터리 |

세션(대화)과 실행 환경의 파일 수명은 분리됩니다. BMA 세션을 삭제해도 host/S3의 파일은 지워지지 않습니다.

## 핵심 개념

| 개념 | 설명 |
|------|------|
| **Session** | 모델·instructions·tools·IAM role·execution environment를 담는 상태형 대화 |
| **Turn** | 메시지 제출 후 수행되는 한 단위 작업 (추론·툴 호출·출력) |
| **Execution environment** | 명령/로컬 툴이 도는 compute (self-hosted 또는 AgentCore Runtime) |
| **Exec server** | `codex exec-server` 프로세스. 서비스로 outbound 연결 |
| **Items** | 영속 대화 출력 (메시지, reasoning, command 실행, MCP 호출 등) |
| **Events** | SSE 진행 스트림 |
| **Session role** | BMA가 고객 대신 수행하는 작업에 쓰는 IAM 역할 (`role_arn`) |
| **Skills** | `SKILL.md` 기반 재사용 지시문 (`capability_directories`) |
| **MCP** | 실행 환경의 STDIO MCP 서버로 추가 도구 제공 |

### 세션 상태

| 상태 | 의미 |
|------|------|
| `idle` | 현재 턴을 수행 중이지 않음 |
| `in_progress` | 작업 진행 중 |
| `failed` | 실패 — 에러 상세 확인 |

`idle`만으로 성공을 단정하지 마세요. items·터미널 이벤트·command exit code를 확인합니다.

## 실행 환경 선택

| 옵션 | 제공 내용 | 언제 쓰나 |
|------|-----------|-----------|
| **Self-hosted** | 호스트 + workspace + 네트워크 + 실행 중인 exec server | 기존 개발기·컨테이너·온프레미스 compute 활용 |
| **AgentCore Runtime** | exec server가 포함된 AgentCore Runtime | 관리형 런타임 세션·스토리지·네트워킹이 필요할 때 |

예제 bundle에는 둘 다 포함됩니다.

- Self-hosted CDK: IAM 역할 생성 (호스트는 만들지 않음)
- AgentCore CDK: Runtime + storage + networking 생성 (NAT 등 **상시 비용** 주의)

### AgentCore Runtime으로 바꾸기

기본값은 `bma_environment_type: "self_hosted"` + 로컬 `codex exec-server`입니다. **도구 실행 환경만** AgentCore Runtime으로 바꾸려면 config의 environment type·Runtime ARN을 바꿉니다. agent loop·세션·모델 호출은 계속 Bedrock Managed Agents(BMA)가 담당합니다.

| 항목 | 기본 (`self_hosted`) | AgentCore Runtime |
|------|----------------------|-------------------|
| `bma_environment_type` | `self_hosted` | `aws_bedrock_agentcore` |
| `bma_runtime_arn` | (미사용) | `arn:aws:bedrock-agentcore:{region}:{account}:runtime/...` |
| exec server | 로컬 `codex exec-server` (앱이 attach) | Runtime 이미지에 포함 — BMA가 세션마다 기동 |
| `bma_workspace_directory` | 호스트 절대 경로 | **Runtime 안** 절대 경로 (예: `/mnt/workspace`) |
| cold start | 없음(로컬 상시 프로세스) | 첫 메시지에서 Runtime 컨테이너 기동 지연 가능 |
| VPC / 스토리지 | 호스트 네트워크·디스크 | Runtime 네트워크·S3 등 (CDK 예제에 NAT 등 상시 비용 주의) |

#### 1. AgentCore Runtime 준비

1. `codex exec-server`가 들어 있는 AgentCore Runtime을 계정에 만듭니다. 이미지는 **Linux ARM64** Codex가 필요합니다.
2. Runtime **execution role**(이미지·로그·스토리지·exec-server 등록)과 **session role**(BMA가 assume)을 구분합니다.
3. 스택/콘솔에서 Runtime ARN을 확인합니다. (예제 스택 이름: `AcBmaStack`)

문서: [AgentCore Runtime](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-agentcore.html) · [prerequisites](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-prerequisites.html)

#### 2. 이 프로젝트에서 전환

`application/config.json`을 수정합니다. `bma_agent._environment_payload`가 세션 `environment`에 그대로 넣습니다.

```json
{
  "bma_environment_type": "aws_bedrock_agentcore",
  "bma_runtime_arn": "arn:aws:bedrock-agentcore:us-east-1:ACCOUNT:runtime/YOUR-RUNTIME-ID",
  "bma_runtime_qualifier": "DEFAULT",
  "bma_workspace_directory": "/mnt/workspace",
  "bma_capability_directories": ["/mnt/workspace/skills"]
}
```

세션에 전달되는 environment 형태:

```json
{
  "type": "aws_bedrock_agentcore",
  "runtime_arn": "arn:aws:bedrock-agentcore:us-east-1:ACCOUNT:runtime/YOUR-RUNTIME-ID",
  "runtime_qualifier": "DEFAULT",
  "workspace_directory": "/mnt/workspace",
  "capability_directories": ["/mnt/workspace/skills"]
}
```

- workspace / capability 경로는 **호스트 경로가 아니라 Runtime 컨테이너 안 경로**여야 합니다.
- Runtime 모드에서는 로컬 `codex exec-server` attach가 필요 없습니다. (`bma_codex_path`는 self-hosted용)

#### 3. IAM 확인

installer가 만든 session role(`BedrockManagedAgentsPreviewInferenceServiceRole`)에는 이미 다음이 포함되어 있습니다.

- `bedrock-agentcore:InvokeAgentRuntime`
- `bedrock-agentcore:StopRuntimeSession`
- `bedrock-agentcore:InvokeGateway`

가능하면 `Resource`를 해당 Runtime ARN / endpoint ARN으로 좁히세요. Runtime execution role은 session role과 **별개**로 유지합니다.

#### 4. 동작 확인

```bash
# UI 재시작 후 새 Task에서 메시지 전송
./run_local.sh
```

첫 턴에서 Runtime 컨테이너 기동(cold start)이 있을 수 있습니다. 로그에 self-hosted exec-server spawn이 없어야 정상입니다.

#### 5. 되돌리기

```json
{
  "bma_environment_type": "self_hosted",
  "bma_workspace_directory": "/ABS/PATH/to/managed-agents-for-openai/application/workspace",
  "bma_capability_directories": [
    "/ABS/PATH/to/managed-agents-for-openai/application/workspace/skills"
  ]
}
```

`bma_runtime_arn`은 남겨 둬도 되고, `self_hosted`일 때는 무시됩니다. Codex ≥ 0.154.0과 `bma_codex_path`가 다시 필요합니다. 전환 후에는 **새 Task**로 확인하세요.

#### 언제 Runtime을 쓰나

- 세션마다 **격리된 컨테이너**·관리형 스토리지가 필요할 때
- 사설 리소스만 닿게 **VPC 네트워크**를 걸 때
- 로컬에 `codex exec-server`를 상시 돌리기 어려울 때

로컬 개발·빠른 응답·cold start 회피가 목표면 기본 `self_hosted`를 유지하세요.

## Regional endpoints

요청은 지원 Region의 `bedrock-mantle` 엔드포인트로 보내고, 서명 서비스는 `bedrock-mantle`입니다.

| AWS Region | Region code | Endpoint |
|------------|-------------|----------|
| US East (N. Virginia) | `us-east-1` | `https://bedrock-mantle.us-east-1.api.aws` |
| US West (Oregon) | `us-west-2` | `https://bedrock-mantle.us-west-2.api.aws` |
| US East (Ohio) | `us-east-2` | `https://bedrock-mantle.us-east-2.api.aws` |

- 세션 API: `/openai/v1/agents/sessions`
- 모델 목록: `/v1/models` (카탈로그에 있어도 BMA 호환·계정 권한이 별도로 필요)
- 이 프로젝트 기본 모델: `openai.gpt-6.1-sol` (`GPT 6.1 Sol`)

## 설치 / 사전 준비

문서: [Set up permissions and prerequisites](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-prerequisites.html)

### 필수 도구

- Node.js 20+ / npm
- AWS CLI v2 (`aws configure export-credentials` 포함)
- Bash, SigV4 지원 `curl`, `jq`
- **Codex CLI ≥ 0.154.0** (`codex exec-server` 포함)
- AgentCore 예제: Python 3.12+, Docker (Linux ARM64 빌드)

에이전트가 접근할 파일·툴·권한이 있는 **전용 workspace**를 쓰세요.

### AWS 자격 증명 / Region

```bash
export AWS_PROFILE=my-deployment-profile
export AWS_REGION=us-east-1
export AWS_DEFAULT_REGION="$AWS_REGION"
export BMA_REGION="$AWS_REGION"
export BMA_ENDPOINT="https://bedrock-mantle.${BMA_REGION}.api.aws"
aws sts get-caller-identity
```

배포 Region, BMA 서명 Region, 엔드포인트를 일치시키세요.

### IAM 역할

| Identity / role | 목적 |
|-----------------|------|
| **Deployment identity** | CDK/CloudFormation·IAM 등 예제 리소스 생성/삭제 |
| **BMA client identity** | 세션·이벤트 API 서명. BMA 권한 + session role에 대한 `iam:PassRole` |
| **Session role** | BMA가 assume (추론·설정된 AWS 연동). 세션 생성 시 `role_arn` |
| **AgentCore Runtime execution role** | Runtime 이미지·로그·스토리지·exec-server 등록용 (session role과 별개) |

예제 기본 session role 이름: `BedrockManagedAgentsPreviewInferenceServiceRole`  
다른 역할을 쓰려면 `BMA_INFERENCE_ROLE_ARN`을 설정합니다.

배포 후 스택 출력의 `BmaAccessRoleArn`으로 클라이언트 프로필을 구성할 수 있습니다.

```bash
BMA_ACCESS_ROLE_ARN=$(aws cloudformation describe-stacks \
  --stack-name BmaSelfHostedStack --region "$BMA_REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='BmaAccessRoleArn'].OutputValue | [0]" \
  --output text)
aws configure set profile.bma-client.role_arn "$BMA_ACCESS_ROLE_ARN"
aws configure set profile.bma-client.source_profile my-deployment-profile
aws configure set profile.bma-client.region "$BMA_REGION"
export AWS_PROFILE=bma-client
```

AgentCore 예제 스택 이름은 `AcBmaStack`입니다.

### 예제 bundle + Codex 바이너리

1. BMA example bundle 다운로드·압축 해제 (`self-hosted/`, `acr/`, 빈 `bin/`)
2. 호스트에 맞는 Codex 0.154.0 아카이브 다운로드·배치

| Execution host | Codex archive |
|----------------|---------------|
| macOS Apple Silicon | macOS ARM64 |
| Linux x86-64 | Linux x86-64 |
| AgentCore Runtime / Linux ARM64 | Linux ARM64 |

```bash
mkdir -p bin
tar -xzf /path/to/codex-....tar.gz -C bin
# 호스트에 맞게 실행 파일명을 bin/codex 로 정리
chmod +x bin/codex
```

AgentCore 이미지에는 **항상 Linux ARM64** Codex를 넣습니다 (Mac에서 배포해도 동일).

### CDK bootstrap

```bash
npm ci
npx cdk bootstrap
```

### 모델 선택

```bash
export BMA_MODEL=openai.gpt-6.1-sol
```

선택적 Python 클라이언트로 카탈로그 조회:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 bma_client.py GET /v1/models
```

## Self-hosted로 첫 에이전트 실행

문서: [Run your first agent with self-hosted compute](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-self-hosted.html)

호스트는 BMA 엔드포인트로 **outbound HTTPS + WebSocket**이 필요합니다. 에이전트가 환경을 쓰는 동안 exec-server를 계속 띄워 둡니다.

### 1. IAM 스택 배포

```bash
cd self-hosted
npm ci
npx cdk bootstrap
npm run deploy
```

이미 다른 스택이 `BedrockManagedAgentsPreviewInferenceServiceRole`을 소유하면:

```bash
npm run deploy -- --parameters ManageCustomerInferenceRole=false
```

### 2. Workspace + 세션 생성

```bash
export AWS_PROFILE=my-bma-client-profile
export BMA_REGION=us-east-1
export BMA_ENDPOINT="https://bedrock-mantle.${BMA_REGION}.api.aws"
export BMA_WORKSPACE_DIRECTORY="$PWD/workspace"
mkdir -p "$BMA_WORKSPACE_DIRECTORY/skills"

./scripts/bma/0.create-session.sh
```

성공 시 session ID·environment ID·model·role ARN이 반환되고, `scripts/bma/.bma-session.env`에 저장됩니다 (액세스 키는 저장하지 않음).

### 3. Exec server attach

다른 터미널에서:

```bash
export AWS_PROFILE=my-bma-client-profile
./scripts/bma/1.attach-exec-server.sh
# 또는: ./scripts/bma/1.attach-exec-server.sh /path/to/host/codex
```

연결이 잡힐 때까지 프로세스를 유지합니다. 등록·WebSocket 핸드셰이크는 SigV4로 인증됩니다.

### 4. 작업 제출

```bash
./scripts/bma/2.submit-turn.sh "Run: uname -a"
./scripts/bma/3.read-result.sh

./scripts/bma/2.submit-turn.sh "Summarize the operating system information you just retrieved."
./scripts/bma/3.read-result.sh
```

입문 워크플로에서는 한 번에 한 턴씩 처리합니다.

### 5. 세션 삭제

```bash
./scripts/bma/4.delete-session.sh
```

exec-server를 중지합니다. workspace 파일은 host에 남습니다. IAM 스택 제거는 [cleanup](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-cleanup.html)을 따릅니다.

## 세션 · 이벤트 · 결과 활용

문서: [Work with sessions, events, and results](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-sessions.html)

관련 작업 묶음마다 **하나의 세션**을 만들고, 메시지를 이어 보낸 뒤 더 이상 필요 없으면 삭제합니다. 동시 세션은 `BMA_STATE_FILE`을 분리하세요.

### REST API 요약

| Operation | Method / path |
|-----------|----------------|
| Create session | `POST /openai/v1/agents/sessions` |
| List sessions | `GET /openai/v1/agents/sessions` |
| Get session | `GET /openai/v1/agents/sessions/{session_id}` |
| Delete session | `DELETE /openai/v1/agents/sessions/{session_id}` |
| Submit input | `POST /openai/v1/agents/sessions/{session_id}/events` |
| Stream events | `GET /openai/v1/agents/sessions/{session_id}/events` (`text/event-stream`) |
| List items | `GET /openai/v1/agents/sessions/{session_id}/items` |

문서: [BMA preview REST API reference](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-api-reference.html)

### 세션 생성 예시

```json
{
  "agent": {
    "model": "openai.gpt-6.1-sol",
    "instructions": "Use the workspace tools to complete the user's task."
  },
  "environment": {
    "type": "self_hosted",
    "workspace_directory": "/path/to/workspace",
    "capability_directories": ["/path/to/workspace/skills"]
  },
  "role_arn": "arn:aws:iam::123456789012:role/BedrockManagedAgentsPreviewInferenceServiceRole",
  "stream": false
}
```

AgentCore Runtime environment:

```json
{
  "type": "aws_bedrock_agentcore",
  "runtime_arn": "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/example-runtime",
  "runtime_qualifier": "DEFAULT",
  "workspace_directory": "/mnt/workspace",
  "capability_directories": ["/mnt/workspace/skills"]
}
```

- `workspace_directory` / `capability_directories`는 **실행 환경 안 절대 경로**
- `capability_directories`는 최대 32개
- Self-hosted 세션은 exec server attach 전까지 `idle`일 수 있음

### 메시지 제출

```json
{
  "events": [
    {
      "type": "agent.session.input.message",
      "input": [
        {
          "role": "user",
          "content": [
            {"type": "input_text", "text": "Summarize the files in the workspace."}
          ]
        }
      ]
    }
  ]
}
```

성공 응답 body가 비어 있어도 정상일 수 있습니다. 완료는 session state·items·events로 확인합니다.  
모호한 네트워크 실패 후에는 재전송 전에 세션 활동을 확인하세요 (이미 수락됐을 수 있음).

### Items / SSE / 취소

```bash
# 영속 결과 (시간순)
python3 bma_client.py GET "/openai/v1/agents/sessions/${SESSION_ID}/items?limit=100&order=asc"

# 진행 스트림 (작업 제출 전에 열어 두는 것이 좋음)
python3 bma_client.py GET "/openai/v1/agents/sessions/${SESSION_ID}/events" --stream

# 현재 턴 취소 (이미 끝난 툴 side effect는 롤백되지 않음)
python3 bma_client.py POST "/openai/v1/agents/sessions/${SESSION_ID}/events" \
  --body '{"events":[{"type":"agent.session.input.cancel"}]}'
```

클라이언트 disconnect만으로 세션이 삭제되거나 작업이 반드시 취소되지는 않습니다. 재연결 시 session/items API로 상태를 맞춥니다.

## Skills / MCP 활용

문서: [Add skills and tools](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-skills-tools.html)

### Skills

Skill = `SKILL.md`가 있는 디렉터리. `environment.capability_directories` 아래 둡니다.

```bash
mkdir -p "$BMA_WORKSPACE_DIRECTORY/skills/hello-docs"
cat > "$BMA_WORKSPACE_DIRECTORY/skills/hello-docs/SKILL.md" <<'EOF'
---
name: hello-docs
description: Verify the documentation example in this workspace.
---

When asked to run hello-docs, write the text BMA_DOCS_VERIFIED to
verified.txt in the current workspace, read it back, and return that text.
EOF
```

세션 생성 → exec server attach → `2.submit-turn.sh "Run the hello-docs skill."`

- Skills는 파일시스템 콘텐츠입니다. S3가 필수는 아님 (이미지에 포함, 마운트, host 배치 가능)
- Skill이 쓰는 명령·의존성은 **실행 환경에 실제로 있어야** 함
- AgentCore 예제는 S3 Files로 skills를 `/mnt/bma/skills`에 마운트한 뒤 `/mnt/workspace/skills`로 복사

### MCP: STDIO와 AgentCore Gateway

**BMA는 STDIO MCP와 AgentCore Gateway MCP를 모두 지원합니다.**  
형제 프로젝트 `../claude-managed-agent`(Bedrock **Claude Managed Agents**)는 **AgentCore Gateway만** 받고, 로컬 STDIO MCP를 세션에 직접 붙일 수 없습니다.

| | **이 프로젝트 (BMA)** | **claude-managed-agent (CMA)** |
|--|----------------------|-------------------------------|
| STDIO MCP (`npx` / `python mcp_server_*.py`) | **가능** (self-hosted면 host 경로, AgentCore면 컨테이너 경로) | **불가** — 세션에 직접 등록 안 됨 |
| AgentCore Gateway | **가능** (`type: mcp` + `connector_id` = Gateway ARN) | **가능** (`type: aws_agentcore_gateway` + `gateway_arn`) |
| UI 목록 | `application/mcp.list` (agent-skills에서 동기화 가능) | Gateway로 올린 이름만 (`websearch`, `use-vault` 등) |

이 UI에서는 선택 MCP를 `managed_capabilities.resolve_bma_mcp_tools()`로 `agent.tools`에 넣습니다.

- `agent-gateway` / `websearch` / `use-vault` → 공유 Gateway ARN을 `connector_id`로 1회 부착
- `tavily`, `web_fetch`, `notion` 등 → sibling `agent-skills` 스크립트·바이너리로 **STDIO** (`type: mcp`, `transport.type: stdio`)
- self-hosted에서는 시크릿을 `transport.env`에 넣지 말고 `env_vars` + exec-server 프로세스 env로 주입

#### STDIO MCP (문서 예제)

세션 생성 전에 MCP 환경 변수를 설정합니다 (예제 `mcp/word_count.py`).

```bash
export BMA_MCP_LABEL=word_tools
export BMA_MCP_COMMAND="$(command -v python3)"
export BMA_MCP_CWD="$BMA_WORKSPACE_DIRECTORY"
MCP_SCRIPT="$(cd ../mcp && pwd)/word_count.py"
export BMA_MCP_ARGS_JSON="$(jq -cn --arg script "$MCP_SCRIPT" '[$script]')"
export BMA_MCP_ALLOWED_TOOLS_JSON='["word_count"]'
export BMA_STATE_FILE="$PWD/scripts/bma/.mcp-session.env"

./scripts/bma/0.create-session.sh
```

OpenAI/BMA Agents API 형태 (이 프로젝트가 세션에 넣는 STDIO 스키마):

```json
{
  "type": "mcp",
  "server_label": "my_server",
  "transport": {
    "type": "stdio",
    "command": "/opt/tools/my-server",
    "args": [],
    "cwd": "/mnt/workspace",
    "env_vars": ["MY_API_KEY"]
  }
}
```

여러 서버는 `config.json`의 `bma_mcp_servers` 또는 UI 선택 + agent-skills 매핑으로 구성합니다.

- `server_label`은 고유해야 함
- AgentCore에서는 `command`/`args`/`cwd`를 **컨테이너 절대 경로**로
- credentials를 세션 JSON의 `transport.env`에 넣지 말 것 (self-hosted는 `env_vars` + 실행 환경)
- `allowed_tools`를 생략하면 해당 서버의 모든 툴 허용

#### AgentCore Gateway MCP (`agent-gateway`)

`config.json`에 sibling에서 가져온 Gateway ARN이 있으면 UI에서 `agent-gateway` / `websearch` / `use-vault`를 켤 때 아래가 붙습니다.

```json
{
  "type": "mcp",
  "server_label": "agent-gateway",
  "connector_id": "arn:aws:bedrock-agentcore:us-west-2:ACCOUNT:gateway/agent-gateway-..."
}
```

installer가 `mcp.list`를 agent-skills에서 동기화하고, `agent-gateway` Gateway 설정을 `claude-managed-agent` / `agent-skills` config에서 import합니다.  
CMA에서 `tavily`·`memory` 같은 STDIO MCP를 쓰려면 Gateway(또는 Runtime)로 올린 뒤 ARN을 등록해야 합니다 — 자세한 절차는 `../claude-managed-agent/README.md`의 MCP 절을 보세요.

### Memory / Preview 제한

- 세션 대화 + workspace 파일로 컨텍스트를 유지합니다. **세션 간 내장 long-term memory는 없음** — 필요하면 별도 저장소를 직접 준비·권한 부여
- Preview에서 **subagents**, **programmatic tool calling (code mode)** 미지원 — 세션 설정에서 켜지 말 것

## 과금

- **모델 추론** + 애플리케이션이 쓰는 **AWS 리소스**에 과금
- AgentCore 예제는 storage·networking(NAT gateway 등)을 만들 수 있어, BMA 턴이 없어도 스택이 떠 있으면 비용이 날 수 있음
- 끝나면 예제 리소스를 cleanup하세요

## Claude Managed Agents와의 차이

| | **BMA for OpenAI** | **Claude Managed Agents** |
|--|--------------------|---------------------------|
| Harness | OpenAI Codex | Anthropic Claude용 |
| API | `/openai/v1/agents/sessions`, `bedrock-mantle` | Claude Managed Agents Bedrock API |
| Exec 연결 | `codex exec-server` | (제품별 환경/샌드박스) |
| Skill 스크립트 | self-hosted workspace에 있으면 **bash로 실행 가능** | 기본 `anthropic-self-hosted`는 **SKILL.md 프롬프트만** (스크립트는 S3/Runtime 마운트 필요) |
| MCP | **STDIO + AgentCore Gateway** | **AgentCore Gateway만** (로컬 STDIO 직접 부착 불가) |
| 공통점 | Stateful session, Skills, MCP, 고객 계정에서 툴 실행, Preview | 동일 계열의 매니지드 에이전트 패턴 |

로컬 UI + Claude CMA 연동 예제는 `../claude-managed-agent`를 참고하세요.

## 문서 맵

| 주제 | 링크 |
|------|------|
| 개요 | [bedrock-managed-agents-openai](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai.html) |
| 사전 준비 | [prerequisites](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-prerequisites.html) |
| Self-hosted | [self-hosted](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-self-hosted.html) |
| AgentCore Runtime | [agentcore](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-agentcore.html) |
| Sessions / Events | [sessions](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-sessions.html) |
| Skills / Tools | [skills-tools](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-skills-tools.html) |
| Security / IAM | [security](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-security.html) |
| API reference | [api-reference](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-api-reference.html) |
| Preview 제한 | [limitations](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-limitations.html) |
| Troubleshooting | [troubleshooting](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-troubleshooting.html) |
| Cleanup | [cleanup](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-managed-agents-openai-cleanup.html) |
| 제품 페이지 | [Managed Agents for OpenAI](https://aws.amazon.com/bedrock/managed-agents-openai/) |

## 실형 결과

아래와 같이 Skills를 이용헤 데이터를 조회하고 결과를 markdown으로 보여줍니다. 

<img width="1337" height="970" alt="image" src="https://github.com/user-attachments/assets/9639d0d0-9494-4fa7-a998-da8bda84938f" />
