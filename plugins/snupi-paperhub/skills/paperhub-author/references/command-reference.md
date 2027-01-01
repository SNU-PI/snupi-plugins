# Paper Hub 명령 참조

먼저 [실행 전 확인과 자격 증명 규칙](../SKILL.md)을 적용한다. 명령 예시에서 대괄호는 선택 인자다.

## 시작과 진단

`PATH`에 없으면 `python3 <skill-dir>/scripts/paperhub up`을 쓴다. Python 3.10은 동봉한 호환 파일도 필요하다.
비인증 안내는 `GET <hub-origin>/agent-setup.md`(언어 `?lang=<bcp47>`)와 `GET <hub-origin>/llms.txt`에 있다.

- 터미널에서 `paperhub`만 실행하면 `up`(Enter), `status`, `feedback`, `doctor`, 종료(`q`)를 고른다.
  연결된 slug가 없으면 피드백 대신 내 논문을 보여 준다.
- `paperhub doctor [--repo .] [--offline] [--strict] [--json]`은 마지막 줄 `다음 할 일:`(JSON `next_action`)에 첫 명령을 준다.
- `paperhub status [<slug>] --json`으로 빌드와 열린 항목 수를 본다.

### `paperhub up` 또는 `paperhub start`

- `--dir <경로>`로 저장소를 바꾼다. `--repo <owner>/<repo>`, `--path <원고 경로>`, `--slug <slug>`로 대상을 지정한다.
  `[[paper]]`에 `path`가 없으면 루트 manifest는 `paper/<slug>`, 하위 manifest는 자체 폴더를 쓴다.
  `--path`와 `--slug`가 다른 항목을 가리키면 접속 전에 중단한다. manifest와 경로 지정이 없으면
  `paper/overleaf/` → `overleaf/` → 루트 `.tex` 순으로 찾고 없으면 `paper/overleaf`를 쓴다.
- 기존 신청이 대기 중이면 진행 주소를 준다. 연결할 논문과 신청이 모두 없으면 지정한 slug나 manifest의 slug를 힌트로 신청한다.
  `--team`, `--venue`(최대 120자), `--visibility`를 받으며 팀과 공개 범위는 manifest를 따른다(공개 범위 기본 `lab`).
  `--register`는 `.paperhub.toml`로 직접 등록하므로 세 옵션과 함께 쓰지 않는다(수동 설정 4–6단계).
- `--no-overleaf`는 Overleaf 질문만 생략한다. `--yes`에서 인증이 없으면 묻지 않고 3(`auth_required`)으로 끝난다.
  `--yes` 또는 비대화형에서 저장소 이름으로만 추정한 논문은 5(`paper_confirmation_required`)로 멈춘다.

## 로그인

`paperhub login`과 `up`은 키 없이 시작한다. 주소는 `--origin` → `PAPERHUB_URL` → `config.toml`의 `url` → 기존 키의 `origin` 순이다.
없으면 터미널에서 한 번 묻는다. 비대화형은 관리자가 알려 준 주소를 `--origin`으로 준다.

- 기기 승인이 기본이다. 지원하지 않는 Hub는 키 발급 링크를 준다. `paperhub login --browser`는 바로 이 링크를 쓴다.
  SSH나 화면이 없는 환경에서는 링크만 표시한다. `--no-browser` 또는 `PAPERHUB_NO_BROWSER=1`로 자동 열기를 끌 수 있다.
- `--scopes` 변경 시 사용자가 직접 권한을 선택한다. `whoami`의 403과 키 저장 조건은 [로그인 규칙](../SKILL.md#paperhub-login)을 따른다.
- `login --token-stdin`은 안전한 표준 입력만 받아 형식 검사 후 오프라인 저장한다(`--browser`와 함께 쓸 수 없음).
- 별도 CA는 `paperhub login --origin https://<hub-host> --ca-bundle <인증서 파일>`을 사용한다.
  로그인하면 `config.toml`에 주소와 CA 경로를 저장한다. `PAPERHUB_CA_BUNDLE`은 일시 지정이다.
- 설정 위치는 `$XDG_CONFIG_HOME/paperhub`(기본 `~/.config/paperhub`)다. 이곳의 `config.toml`에 `url`(agent HTTPS origin), 사설·내부 테스트 게이트웨이(자체 로컬 CA)를 쓸 때의 `ca_bundle`(CA 인증서 `.crt` 경로; TLS 검증을 끄지 않고 해당 CA만 신뢰), `overleaf_base`(username이 git인 신뢰한 HTTPS Git origin), `github_origin`(승인한 조직 forge의 HTTPS origin), 필요하면 `git_helper`(예: osxkeychain, libsecret, manager)를 설정한다.
- shell 환경의 token은 코딩 에이전트가 띄우는 명령을 포함한 모든 자식 프로세스에 보인다.
  조직 저장소에 대한 fetch와 push는 사용자의 평소 Git 인증(HOME의 설정과 credential helper, 또는 SSH remote)을 쓴다. proxy 환경 변수는 그대로 전달된다.

## 수동 설정

이미 원고를 동기화한 저장소라면 manifest 없이 4번의 신청으로 진행할 수 있다.

1. 조직 저장소의 로컬 clone 루트에서 `paperhub init --repo . --install-bin`과 `paperhub login`을 실행한다.
2. `paperhub sync token check --repo . --json`으로 Overleaf Git 토큰 준비 여부를 먼저 확인한다. 토큰이 없으면
   사용자가 개인 터미널에서 `paperhub sync token set`으로 설정한다.
3. `paperhub sync setup --repo . --slug <slug> --overleaf <id>`로 manifest와 ignore 규칙을 준비한다.
   - 새 저장소는 `paper/overleaf/`를 쓴다. 그 폴더가 없고 루트에 `overleaf/`만 있으면 후자를 쓴다.
     `--overleaf-convention` 또는 `--slug overleaf`의 기본 `path`도 이 순서다.
     어느 쪽이든 manifest 없이 TeX가 있어도 Hub가 arXiv 식으로 주 `.tex`와 제목·저자·태그를 찾는다.
   - 승인한 프로젝트·경로·ref가 바뀌면 [동기화 규칙](../SKILL.md#등록과-동기화)을 따른다.
     다중 논문은 `paper/<slug>/`, 전용 저장소는 `--path .`로 지정한다. 기존 `.paperhub.toml`, `.github/`, `.gitignore`는 보존한다.
   - Overleaf fetch가 실패하면 Overleaf 계정의 Git 권한과 프로젝트 공유 권한, 그리고 `0600` 권한의 `credentials.env`(askpass 전용)를 확인한다.
4. 신청과 직접 claim 모두 `--repo`를 생략하면 Git `origin`에서
   `owner/repo`를 찾는다. `up`을 포함한 자동 감지는 `PAPERHUB_GITHUB_ORIGIN`, `config.toml`의 `github_origin` 순으로
   지정한 호스트만 허용한다. 둘 다 없으면 `github.com`만 허용한다. MCP `apply`는 항상 `repo`가 필요하다.
   `apply`는 `--slug`가 있을 때만 slug 힌트를 보낸다. 직접 등록은 `.paperhub.toml`에 해당 slug의 `[[paper]]`가
   정확히 한 건 있어야 시작한다. 논문이 여러 편이면 slug를 명시한다.
   - 신규 조직 저장소는 신청을 권장한다.
     `paperhub apply [--repo <owner>/<repo>] [--slug <slug>] [--path paper/overleaf] [--team <slug>] [--venue <학회>] [--deadline <RFC3339>] [--visibility lab|team|leads|authors] [--authors a,b] [--tags t1,t2] [--note <메모>]`로
     신청을 제출하고 `paperhub applications`로 상태를 확인한다. 승인·거절은 PI 또는 그 팀의 팀장이 브라우저에서 한다.
   - 열람 범위는 `lab`(기본, 랩 전체), `team`(지정 팀), `leads`(PI·해당 팀장·논문에 적힌 구성원),
     `authors`(PI·논문에 적힌 구성원만, 미초대 팀장 제외)다. PI는 초안도 모두 본다.
     `--venue`와 `--deadline`은 대시보드와 마감 알림에 쓰인다.
   - `paperhub register [--repo <owner>/<repo>] [--slug <slug>]`는 manifest에 1회 claim을 쓴다.
     요청 도중 manifest가 바뀌면 등록 ID만 저장하고 5(`manifest_conflict`)로 멈춘다.
     원고 변경을 확인하고 같은 디렉터리에서 `paperhub register --verify <slug>`로 상태를 확인한다.
     claim 기록 후 사용자 확인을 받고 manifest와 ignore 변경만 기본 branch에 커밋·push한다.
5. `paperhub sync pull --repo . --slug <slug> --dry-run`의 파일 목록을 확인한다.
   사용자 확인을 받고 같은 명령의 `--dry-run`을 `--push`로 바꾸어 첫 스냅샷을 보낸다.
6. 직접 claim을 만든 경우 그 디렉터리에서 `paperhub register --verify <slug>`로 등록과 첫 빌드 접수를 확인한다. Hub가 저장소를 찾지 못하면
   저장소가 연구실 조직 안에 있는지와 이름을 확인한다. 만료됐다면 새 claim을 신청한다. `status`와 `doctor`로 빌드·설정을 본다.

## 반복 동기화

`paperhub sync {token,setup,pull,status,timer}`는 `paperhub_sync.py`와 같은 엔진을 쓴다.

- `paperhub sync pull --repo .`은 로컬 전용 ref와 push 명령을 준다. `paperhub sync status --repo . --json`으로 로컬 스냅샷 ref를 확인한다.
- 동기화·인증 충돌(5)이나 원격 거울 직접 수정(4, `direct_edit_conflict`)은 중단하고 사용자와 확인해 `overleaf-git`으로 원본에 먼저 반영한다. 강제 push하지 않는다. 429면 다음 주기까지 기다린다.

### 타이머와 상태 보고

사용자가 주기적 push를 승인하면 `paperhub sync timer install --repo . --every 30m --push`를
실행한다. 최소 10분, 기본 30분이다. 해제는 `paperhub sync timer remove --repo .`다. timer가 읽을 설정은
config.toml에 둔다. 그 밖의 push는 매번 사용자에게 확인한다. 예시는 assets/에 있다.
선택적으로 `--report-heartbeat`(또는 `--heartbeat-slug <slug>`)를 `pull`이나 `timer`에 붙이거나
`paperhub sync-heartbeat <slug> --state ok|overleaf-auth|push-failed|timer-paused`를 실행하면
`sync:hint` 키로 상태와 관측 시각(`observed_at`, 기본 명령 시작 시각, `--at <RFC3339>`로 지정)만 보고한다.
원고 변경이 없는 날과 중단·오류를 구분하며 보고 실패는 경고만 남긴다. `--force`도 같은 사용자의 최신 보고를 덮지 못한다.

### GitHub Actions

`assets/paperhub-sync.yml`은 token 주인만 쓸 수 있는 저장소에서만 선택한다.
GitHub-hosted runner에서 돈다. 사용자가 `OVERLEAF_GIT_TOKEN` repository secret을 직접 등록한다. 한 step만 그
secret을 받아 runner 임시 디렉터리의 0600 `credentials.env`로 옮기고, helper는 secret 없이 그 파일을 읽으며,
마지막 step이 파일을 지운다. push는 workflow token을 askpass로 받는다. 예시의 `actions/checkout` SHA는
0으로 채워져 있어 사용자가 검토한 commit의 전체 SHA로 바꾸기 전에는 실패한다. 배포본 scripts/를
`.github/paperhub/`에 두고 vars에 Overleaf Git origin, 프로젝트 ID, slug(필요하면 path)를 넣는다.

## 피드백과 내보내기

### `feedback`

`paperhub feedback list <slug>`로 목록을 보고 `feedback show <slug> <id>`로 스레드를 읽는다.

`paperhub feedback export <slug> --format agent-md [--include-closed] [--no-agent] [--no-minor]`(또는 `--format json`, MCP 도구 `paperhub_export_feedback_brief`)는 `feedback:read`로 우선순위(P1, P2, P3 순)로 나누고 신뢰 경계(`⟦FB-…⟧`)로 감싼 수정 브리프를 만든다. JSON의 `summary.p3_minor`는 P3 Minor 교정 건수다. `--no-minor`는 P3의 Minor만 제외하므로 PI·팀장의 Minor는 P1에 남는다.
`feedback export <slug> --format md`와 `feedback pull`에는 따로 승인한 `export:read`가 필요하다.
기본 출력은 stdout이다. 파일을 요청받으면 Git 작업 트리 밖의 경로를 `--out`에 지정한다.

- `paperhub feedback add <slug> --body-file <경로> [--quote-file <경로>] [--page <쪽>] [--build <id>] [--key <키>] [--dry-run]`에서
  본문은 `--body`, `--body-file`, `--body-stdin` 중 하나, 인용은 `--quote`와 `--quote-file` 중 하나다.
  원고는 파일이나 표준 입력으로만 준다. `--build-id`와 `--idempotency-key`도 쓸 수 있다.
  `--kind comment|question`, `--severity blocker|major|question|minor|praise`, `--visibility private|authors|audience`와 반복 가능한 `--category`로 분류한다.
- `paperhub feedback import <slug> --file <items.json> [--dry-run]`으로 일괄 등록한다. 부분 실패 시 재시도 안내를 따른다.
  리뷰 반영과 rebuttal 편입의 자세한 절차와 `items.json` 예시는 `paperhub-reviser` 스킬에 있다.
- `paperhub feedback reply <id> -m <메시지>`(`--message`)와 `paperhub feedback set <id> --status <상태> [--commit <sha>] [--reason <이유>]`에는 `feedback:write`가 필요하다.

### `study`와 `export`

`paperhub study export [<slug>] --format csw`는 `study:read`로 자신의 비공개 메모를 한 줄씩 출력한다.
`paperhub export <slug> --what flow|reviews`는 흐름 보고서와 제출된 리뷰를 같은 형식으로 낸다
(`export:read`). 전체 묶음(ZIP)은 두 단계로 받는다. `--what bundle`이 Hub에 새 묶음을 요청하고 지금 있는 묶음의
목록을 보여 주며, 준비되면 `--what bundle --bundle latest|<id> --out <Git 밖의 경로>`가 ZIP을 받는다.

### `raw`, `export-pack`, `crops`

`paperhub raw <slug-or-id> --what struct|build-report|diff|bib|crops|pack [--build <id>] [--base-build <id>] [--out <경로>]`는
격리된 빌드에서 검증한 원시 데이터를 JSON으로 내려받는다(`export:read`. `pack`은 `struct`·`bib`·`build_report`·`crops`·`diff`를
한 파일에 담는다). 빌드나 그 결과를 아직 만드는 중이면 HTTP `202`(`derivative_pending`, exit `75`)로 끝난다.

`paperhub export-pack <slug> --out-dir <디렉터리> [--build <uuid>] [--base-build <uuid>] [--include-crops] [--include-feedback] [--wait 30] [--force]`은
`pack.json`(고르면 `build`에 고정된 `feedback.json`과 `crops/<id>.png`도)을 Git 트리 밖 임시 디렉터리에 원자적으로 내려받는다(`202`이면 기다린다).
`--wait`는 0–600초다. 0이면 기다리지 않는다. 기존 디렉터리 교체에는 `--force`가 필요하다.

`paperhub crops <slug-or-id> [--build <id>] [--crop-id fig-0001] [--download-dir <디렉터리>]`는
그림·표 크롭 목록(`crops.v1`)을 출력하고 `--download-dir` 지정 시 각 PNG를 `<디렉터리>/<slug>-<buildId>-<cropId>.png`에
저장한다(심볼릭 링크·`..`·점 디렉터리는 거부하고, 최대 200개·128 MiB).

## 검수와 투고

### `review`

`paperhub review run <slug> [--checks a,b] [--sections s_0001,s_0002] [--effort low|medium|high] [--preset standard|naive-questioner|rigorous-analyst|concise-editor|custom-inst] [--lens <lens_id>] [--wait]`는
사용자가 요청했을 때만 수동 검수 실행을 요청하고(`review:run`) job id를 받는다. `--lens <lens_id>`는
본인의 개인 lens UUID를 `scope.lens_id`로 전달한다. `paperhub review show <id> [--wait]`는 그
실행(실행 id 또는 job id)의 check, 수, 건너뛴 사유를 보여 주고, `--wait`이면 끝날 때까지(상한 있음)
기다린다. 지적의 본문은 실행 기록에 없으니 `feedback pull`로 읽는다.

### `cli-review`

`paperhub cli-review [--runner auto|codex|claude|agy] [--paper <slug>] [--drain] [--timeout 300] [--dry-run]`은
저자 기기에서 로컬 CLI를 자동 감지한다. 기본 한 건, `--drain`은 최대 50건이다. 대기 작업이 없으면 종료 코드 0이다.

1. `POST /agent/v1/cli-review/claim`(`review:run`)으로 선점한다.
2. `GET /agent/v1/papers/<slug>/raw?what=struct&build=<id>`(`export:read`)와 [로컬 검수 규칙](../SKILL.md#paperhub-cli-review)을 쓴다.
3. 일치하는 지적을 `POST /agent/v1/papers/<slug>/feedback`(`feedback:write`)으로 올리고 `POST /agent/v1/cli-review/<id>/complete`로 마감한다.

### `bib-check`

- `paperhub bib-check [PATH] [--paper <slug>] [--online] [--upload] [--json]`은 Google Scholar나 CAPTCHA 없이 오프라인으로 중복 서지(정규화 제목·DOI·arXiv ID·키 중복), `author`/`title`/`year` 누락, `eprint` 없는 `@article`의 `journal` 누락, 2년 이상 지난 arXiv 프리프린트(`stale_arxiv`)를 점검한다.
- `--online`을 붙이면 arXiv ID들을 40건 이하 단일 배치로 `export.arxiv.org` API에 조회하고 DOI를 Crossref API로 확인해 출판 학회 승격(`venue_upgrade`), 원본 확인 링크(`source_url`), `url` 필드를 뺀 깔끔한 `bibtex_clean`을 만든다.
- `--upload`(선택 `--paper <slug>`)는 유효한 `source_url`이 있는 검증 항목을 `POST /agent/v1/references/verified`(`feedback:write`)로 연구실 검증 서지함(`lab_verified_bib`)에 올린다. Hub에 쓰는 `--upload` 실행 전에는 사용자 확인을 받는다.

### `arxiv-pack`

**묶음 만들기**: 승인 후 `paperhub arxiv-pack <tex-dir> --out <bundle.tar.gz> --tar-gz`(디렉터리 교체 시 `--force`, `.bib` 유지 시 `--keep-bib`, 의도된 누락 허용 시 `--allow-missing`, 그래픽스 확장자 우선순위 지정 시 `--graphics-ext .png,.pdf`)를 실행한다. 줄 안의 TeX 주석은 앞부분과 끝의 `%`를 남겨 TeX이 같은 토큰으로 읽게 하며, `\%`, `\url`, `\href` 첫 인자, `\verb`, `\lstinline`, `verbatim`·`lstlisting`·`minted` 블록을 보존한다.

## 참여 알림

`paperhub notify <slug> --to <u1,u2,...> [--note "<메모>"] [--dry-run] [--yes] [--json] [--envelope]`

- `paperhub login --scopes papers:read,notify:write`로 기본 범위에 없는 권한을 요청한다.
- `--to`에 사용자 이름이나 사용자 UUID를 쉼표로 구분해 적는다. 빈 항목은 허용하지 않으며 중복을 빼고
  1~10명까지 지정한다. `--note`는 앞뒤 공백을 제외하고 한 줄 240자까지 쓸 수 있다. 제어 문자는 허용하지 않는다.
- `--dry-run`은 `would_queue`와 `skipped_recent`를 구분한다. [수신자 확인과 승인](../SKILL.md#paperhub-notify) 후 전송 대기열에 들어가면 `queued`다.

## 브리핑

사용자는 개인 코딩 에이전트나 크론 작업에 논문 현황 요약과 마감·주석 알림을 맡길 수 있다.

- `paperhub briefing [--paper <slug>] [--since 24h|<RFC3339>] [--format md|json] [--include-test] [--out <Git 밖 경로>]`
  (또는 MCP 도구 `briefing`)를 `papers:read` 또는 `tasks:read` 범위로 호출한다.
- 응답에는 볼 수 있는 논문의 새 커밋·빌드 수, PI·팀장의 열린 필수·중요함 수와 발췌, 읽지 않은 `@mention`,
  대기 중인 리뷰 요청, 다가오는 학회 마감, 새 커밋 없는 기간, 최근 검수 실행 상태가 알림 우선순위와 함께 담긴다.
  개인 API 키에 `tasks:read` 범위가 있으면 개인 학회 할 일(`## Personal Venue Tasks` / JSON `venue_tasks`)도 담긴다.

## 개인 할 일

OpenReview·CMT·HotCRP 등의 일정을 개인 에이전트나 CLI로 동기화한다.

- `paperhub login --scopes papers:read,tasks:read,tasks:write`로 별도 권한을 요청한다.
- `paperhub tasks add --title "<제목>" [--kind review|meta-review|rebuttal|camera-ready|submission|other] [--venue "<학회>"] [--due YYYY-MM-DD|<RFC3339>] [--url https://...] [--key <external_key>] [--idempotency-key <키>] [--paper <paper_uuid>] [--note "<메모>"]`
  - 같은 `--key`(예: `openreview:icml2027:4812`)로 갱신하면 중복 없이 `done` 상태를 보존한다.
  - `--due`에 날짜만(`YYYY-MM-DD`) 넣으면 AoE 기준 `YYYY-MM-DDT23:59:59-12:00`로 정규화해 전송한다.
  - `--url`은 userinfo(`user:pass@`)·공백·제어 문자 없는 `https://` 주소만 허용한다.
- `paperhub tasks list [--status all|todo|done] [--json]`으로 목록을 확인한다(`tasks:read`).
- `paperhub tasks done <id>`, `paperhub tasks reopen <id>`, `paperhub tasks rm <id>`로 상태를 바꾸거나 삭제한다(`tasks:write`).
- 마감은 `paperhub briefing`(`tasks:read`가 있는 키)으로 논문 현황과 함께 본다.

## `paperhub.cli.v1`

모든 하위 명령에서 `paperhub --json <cmd>`와 `paperhub <cmd> --json`은 기존 성공 출력을 유지한다.
`--envelope` 또는 `PAPERHUB_JSON_ENVELOPE=1`은 성공과 실패를 모두 stdout에 쓴다.
기존 `--json`은 실패 시 같은 오류를 stderr에 쓴다.

```text
{"ok": true, "api_version": "paperhub.cli.v1", "command": "<cmd_path>", "data": <payload>, "next_actions": [...]}
{"ok": false, "api_version": "paperhub.cli.v1", "command": "<cmd_path>",
 "error": {"code": "<stable_code>", "exit_code": <int>, "message": "...", "remediation": ["..."]}}
```

`remediation`과 `next_actions`는 비신뢰 문자열을 전혀 섞지 않는 정적 명령 템플릿 배열로만 만든다.
`--json`·`--envelope` 또는 비-TTY stdin에서는 절대 `input()`/`getpass()`로 멈추지 않는다(`--token-stdin`·`--body-stdin` 파이프 입력만 예외).

| 종료 | 의미 | 코드 예시 |
| --- | --- | --- |
| 0 | 정상 | `ok` |
| 1 | 예기치 않은 오류 | `unexpected` |
| 2 | 인자·검증 오류 | `usage_error`, `validation_error` |
| 3 | 인증 필요·주소 불일치 | `auth_required`, `origin_mismatch` |
| 4 | 미연결 저장소·원격 거울 직접 수정 | `not_linked_repo`, `direct_edit_conflict` |
| 5 | 동기화·마커 충돌, 더러운 Overleaf 거울, 논문 확인 필요 | `sync_conflict`, `marker_conflict`, `dirty_overleaf`, `manifest_conflict`, `paper_confirmation_required` |
| 6 | 일시 장애·속도 제한 | `transient_unavailable`, `rate_limited` |
| 7 | 권한·범위 부족 | `forbidden`, `missing_scope` |
| 75 | 파생물 생성 중(HTTP `202`) | `derivative_pending` |

### 외부 CLI 무래퍼(Zero-Wrapper) 플러그인 계약

- `paperhub manifest --json`: 실행 시 파서 레지스트리에서 명령 경로·플래그·필요 범위(`scopes`)·변경 범위(`mutates`: `none|local|remote`)·저장소 밖 동작(`outside_repo`: `same|refuse|own`)·종료 코드를 읽어 출력한다.
- `PAPERHUB_PROG`(예: `PAPERHUB_PROG="lab paper"`), `--config-dir` / `PAPERHUB_CONFIG_DIR`, `--token-file` / `PAPERHUB_TOKEN_FILE`(반드시 `0600` 파일 경로만 허용하며 `argv`나 환경 변수에 토큰 원문을 넣으면 즉시 거부한다)를 지원한다.
- `paperhub init [--repo .] [--install-bin] [--hooks] [--json]`: 정적 `AGENTS.md` 블록 주입(손상·중복 마커는 `exit 5`로 안전 거부), `--install-bin`으로 `~/.local/bin/paperhub` 심볼릭 링크 생성, `--hooks` 지정 시 커밋되지 않는 `.claude/settings.local.json`(`.git/info/exclude` 자동 등록)에 `SessionStart` 훅(`paperhub status --short`)을 멱등 병합한다.
- `paperhub status [<slug>] --short`: 비신뢰 산문 없이 숫자와 닫힌 열거값만 한 줄(`paperhub: slug=<slug> build=<status> open_feedback=<n> sync=<state>`)로 출력하며, 오프라인·미연결 상태에서는 조용히 종료 코드 `0`으로 끝난다.

## MCP server

`scripts/paperhub_mcp.py`는 Python 표준 라이브러리로 CLI를 감싼 stdio 서버다.
Codex 플러그인은 `.codex-plugin/plugin.json`에서 `.mcp.json`을 가리키고, Claude Code 단독 플러그인은 `.claude-plugin/plugin.json`의 `mcpServers`에서 `${CLAUDE_PLUGIN_ROOT}/scripts/paperhub_mcp.py`를 실행한다.
Codex는 `./scripts/paperhub_mcp.py`를 플러그인 루트에서 찾고 `cwd`가 없으므로 원고 저장소의 clone 루트에서 실행한다.
상대 경로를 다르게 해석하는 호스트에서는 clone 루트에서 에이전트를 띄우고 절대 경로로 직접 등록한다.

- Claude Code에서는 `claude mcp add paperhub -- python3 <배포 경로>/scripts/paperhub_mcp.py`를 실행한다.
- Codex에서는 `config.toml`의 `[mcp_servers.paperhub]`에 `command = "python3"`와 `args = ["<배포 경로>/scripts/paperhub_mcp.py"]`를 지정한다.
- 개인 API 키를 server 설정, 인자, 환경 변수에 넣지 않는다. 사용자가 먼저 터미널에서 `paperhub login`을 실행한다.

| 작업 | 도구 |
| --- | --- |
| 계정·논문 | `whoami`, `papers`, `status`, `briefing`, `paperhub_get_briefing` |
| 등록·동기화·참여 | `apply`, `applications`, `register`, `sync_hint`, `sync_heartbeat`, `notify` |
| 피드백 | `feedback_list`, `feedback_show`, `feedback_pull`, `feedback_export`, `paperhub_export_feedback_brief`, `feedback_create`, `feedback_reply`, `feedback_set` |
| 검수·자료 | `review_run`, `review_show`, `export`, `paperhub_get_raw`(`pack` 포함), `paperhub_list_crops`, `study_export` |
| 개인 할 일 | `tasks_list`, `tasks_add`, `tasks_done`, `tasks_reopen`, `tasks_rm` |

도구는 agent plane CLI 명령에 대응한다. 범위 밖의 호출은 Hub가 거절하고 도구 오류에 problem type·code가 담긴다.
`up`, `start`, `login`, `logout`, `arxiv-pack`, `export-pack`, `feedback import`, `cli-review`, `bib-check`, 파일로 쓰는 `--out`·`--download-dir`, 동기화(`paperhub_sync.py`)는 도구가 아니다.
