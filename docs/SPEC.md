# Oculix 기능 스펙

이 문서는 Oculix **0.1.0**이 지금 하는 일을 적는다. 제안이나 로드맵이 아니라, 이 저장소 `main`(`438e93e`)과 데스크톱 이미지 [wan/xfce-novnc](https://git.iwanhae.kr/wan/xfce-novnc) `main`(`3ea30e6`, 2026-12-14 23:52 KST, “Improve VNC font clarity and Chromium responsiveness”)을 맞춘 현재 계약이다.

Oculix는 XFCE 데스크톱을 스크린샷으로 보고, 비전 모델에게 다음 동작 하나를 고르게 한 뒤, 그 동작을 컨테이너 안에서 실행한다. 데스크톱 자체, VNC, 브라우저 래퍼는 `xfce-novnc`가 만든다. Oculix는 그 이미지를 빌드하지 않고, 로컬에 이미 있는 태그를 컨테이너로 띄운다.

## 1. 역할

| | Oculix | xfce-novnc |
| --- | --- | --- |
| 저장소 | 이 저장소 | https://git.iwanhae.kr/wan/xfce-novnc |
| 하는 일 | 목표를 받아 화면을 관찰하고, 액션을 고르고, 실행하고, 결과를 남긴다 | Debian 12 위의 XFCE 세션을 TigerVNC와 noVNC로 연다 |
| 화면을 얻는 방법 | 컨테이너 안 `DISPLAY=:1` 루트 윈도우를 `XGetImage`로 읽는다 | X 서버와 noVNC 웹 클라이언트를 띄운다 |
| 입력을 넣는 방법 | `xdotool` | `xdotool`이 설치된 세션을 제공한다 |
| 사람이 보는 방법 | noVNC URL을 알려 준다 | 컨테이너 6080에 noVNC를 연다. VNC(5901)는 컨테이너 로컬호스트에만 연다 |
| 기본 해상도 | 컨테이너에 `VNC_RESOLUTION=1280x800`을 넘긴다 | 변수가 없으면 `1920x1200` |

한 호스트에서 Oculix가 다루는 데스크톱은 컨테이너 하나다. 기본 이름은 `oculix-desktop`이다.

```mermaid
flowchart LR
  caller["CLI / MCP / YAML"] --> loop["AgentLoop"]
  loop --> vlm["VLM"]
  loop --> desk["DockerDesktop"]
  desk --> box["xfce-novnc 컨테이너"]
  box --> x11["XFCE on DISPLAY :1"]
  human["브라우저의 noVNC"] --> box
```

## 2. 한 번 실행하면 일어나는 일

`oculix run`, MCP `run_task`, YAML 스펙은 모두 같은 루프를 탄다.

1. 컨테이너가 돌고 있지 않으면 `docker run -d --rm`으로 띄운다. `xdpyinfo -display :1`이 성공할 때까지 기다린 뒤(한도 30초) 1.5초를 더 쉰다. 이 대기는 X가 응답할 때마다 들어간다. `capture`와 `execute`가 매번 `ensure_running`을 호출하므로, 이미 떠 있는 데스크톱에서도 호출마다 1.5초가 붙는다. 클릭 한 번은 캡처 전 1.5초와 실행 전 1.5초를 모두 지난다.
2. `start_url`(CLI `--url`, MCP `url`, YAML `url`)이 있으면 루프가 돌기 전에 `open_url`을 실행한다. 이 액션은 모델이 고른 것이 아니다.
3. 스텝마다 루트 윈도우를 PNG로 캡처하고, 직전 클릭이 있으면 빨간 과녁을 그려 모델에게 보낸다. 같은 PNG를 `step_NN.png`로 저장한다.
4. 모델은 액션 JSON 하나를 돌려준다. 일시적 실패는 같은 화면으로 최대 3번 재시도한다.
5. `finish`면 루프가 끝난다. 성공 여부는 그 액션의 `passed`다. 그 외 액션은 데스크톱에 실행되고, 다음 스텝의 과녁 위치가 갱신된다.
6. `max_steps`(기본 20) 안에 `finish`가 없으면 실패로 끝난다. 요약은 `Reached max_steps (N) without calling finish.`다.

판정은 별도의 DOM 검사나 픽셀 비교가 없다. YAML `assertions`는 모델 프롬프트에 들어가는 문장이고, 모델이 화면을 보고 `finish.passed`를 고른다.

## 3. 데스크톱 계약

### 3.1 Oculix가 컨테이너를 띄우는 방식

`DockerDesktop.ensure_running`은 이름이 같은 컨테이너가 이미 돌고 있으면 그대로 쓴다. 해상도나 이미지를 바꾼 값은 다음 기동부터 적용된다. 죽어 있는 같은 이름 컨테이너는 `docker rm -f`로 지운 뒤 새로 만든다.

기동 명령은 다음과 같다.

```text
docker run -d --rm --name <name> \
  -p <host-port>:6080 \
  --shm-size=1g \
  -e VNC_RESOLUTION=<WxH> \
  <image>
```

- 이미지는 기본 `xfce-novnc:latest`다. Oculix는 빌드하거나 `docker pull`을 따로 호출하지 않는다. 로컬에 그 태그가 없으면 `docker run`이 Docker Hub `library/xfce-novnc`를 찾다 실패한다. 태그는 `xfce-novnc` 저장소에서 `docker build -t xfce-novnc`로 만든다.
- `--shm-size=1g`는 이미지 README가 Chrome에 요구하는 값이다. Oculix는 항상 이 크기로 띄운다.
- 호스트 포트의 기본값은 6080이고, 컨테이너 쪽은 항상 6080이다. 이미지의 `NOVNC_PORT` 기본값과 같다. 이미지 안에서 이 포트를 바꾸면 매핑이 어긋난다.
- `DockerDesktop(vnc_password=...)`를 직접 만들면 `-e VNC_PASSWORD`가 붙는다. CLI와 MCP는 이 인자를 설정하지 않으므로, 그 경로로 띄운 데스크톱에는 VNC 비밀번호가 없다.
- `VNC_DPI`, `VNC_PORT`, `DESKTOP_USER`는 넘기지 않는다. 이미지 기본값(DPI 96, VNC 5901, 사용자 `debian`)을 쓴다.
- `down`과 `stop`은 `docker stop`이다. `--rm`이라 컨테이너와 그 안의 홈 디렉터리는 함께 사라진다.

준비 완료 판정은 사용자 `debian`, `DISPLAY=:1`로 `xdpyinfo`를 실행해 종료 코드 0을 보는 것이다.

### 3.2 이미지가 제공하는 세션

`xfce-novnc` `3ea30e6` 기준이다.

- Debian 12 (bookworm), XFCE 4.18, TigerVNC, noVNC, websockify. 엔트리포인트는 `tini` → `desktop-entrypoint`다.
- 데스크톱 사용자는 `debian`(uid 1000)이고, 비밀번호 없는 sudo가 있다.
- 디스플레이는 `:1`, 색 깊이는 24, DPI는 96이다. `GDK_SCALE`, `GDK_DPI_SCALE`, `QT_SCALE_FACTOR`는 1이고 커서 크기는 24다. 소프트웨어 렌더링(`LIBGL_ALWAYS_SOFTWARE=1`, `GALLIUM_DRIVER=llvmpipe`)이다.
- VNC는 `-localhost yes`라 컨테이너 안에서만 열린다. 밖으로 나오는 포트는 noVNC다.
- Docker Desktop for macOS의 gVisor에서 TigerVNC 래퍼가 X 서버를 30초 만에 죽이지 않도록, 이미지 빌드가 래퍼의 준비 확인을 패치한다.
- 이미지 빌드가 `/etc/skel`을 `/home/debian`에 복사한다. 기동 시 `~/.config/xfce4`가 없으면 스켈레톤을 다시 깐다. 그 설정이 정하는 화면은 다음과 같다.
  - GTK 테마, 아이콘, 커서는 Adwaita. UI 글꼴은 Inter 11. 안티앨리어스와 medium 힌팅이 켜져 있고, `Xft.rgba`는 `none`이다.
  - 배경은 `/usr/share/backgrounds/xfce/xfce-blue.jpg`이고, XFCE backdrop 스타일 zoomed(화면을 덮는 확대)다. 바탕화면 아이콘은 없다.
  - 위쪽 XFCE 패널(높이 28px, 가로 100%)에는 애플리케이션 메뉴와 시계(`%a %b %d  %l:%M %p`)가 있다.
  - 아래쪽 Plank 독(아이콘 48px, 호버 시 150% 확대)에는 Google Chrome, Thunar, xfce4-terminal이 고정돼 있다.
- 설치된 글꼴에는 Noto, Noto Color Emoji, JetBrains Mono, 그리고 빌드 때 받는 Inter가 포함된다.
- 기본 웹 브라우저는 XFCE helper 기준 `google-chrome`이다.

### 3.3 브라우저

이미지의 `/usr/local/bin/google-chrome-stable`은 래퍼다. amd64에는 Google Chrome, 그 외 아키텍처에는 Debian `chromium`을 실행한다. 빌드 인자 `INSTALL_CHROME=0`으로 만든 이미지에는 둘 다 없고, 독 아이콘과 `open_url`이 실패한다. Oculix는 브라우저가 들어 있는 이미지를 전제로 한다.

래퍼가 항상 붙이는 플래그:

- `--no-sandbox`
- `--disable-dev-shm-usage`
- `--use-gl=angle --use-angle=swiftshader-webgl`
- `--disable-gpu-rasterization`
- `--password-store=basic`
- `--no-first-run --no-default-browser-check`
- `--test-type`

`open_url`은 이 래퍼를 `debian` 사용자로 백그라운드 실행한다.

```text
nohup /usr/local/bin/google-chrome-stable <url> >/tmp/oculix-browser.log 2>&1 </dev/null &
```

셸이 즉시 끝나면 Oculix는 성공으로 보고 2초를 기다린다. Chrome이 그 뒤에 죽으면 `/tmp/oculix-browser.log`에만 남고, Oculix는 그 로그를 읽지 않는다. 다음 스크린샷에서 모델이 보게 된다.

### 3.4 컨테이너 안에 있어야 하는 것

Oculix가 `docker exec`로 호출하는 것이다.

| 용도 | 명령 |
| --- | --- |
| 준비 확인 | `xdpyinfo` |
| 캡처 | `python3` (표준 라이브러리 `ctypes`, `zlib`. 이미지의 `python3-numpy`가 파이썬을 끌어온다) |
| 포인터, 키보드, 스크롤 | `xdotool` |
| URL 열기 | `/usr/local/bin/google-chrome-stable` |
| 리셋 | `bash`, `pkill` |

캡처와 입력은 모두 `-u debian -e DISPLAY=:1`이다.

### 3.5 리셋이 지우는 것

`reset`은 컨테이너가 떠 있을 때만 동작한다. 세션을 재시작하지 않는다.

- `debian` 사용자의 프로세스 중 명령줄이 `chromium`, `chrome`, `xfce4-terminal`에 매칭되는 것을 종료한다.
- 지우는 경로: `~/.config/chromium`, `~/.cache/chromium`, `~/.config/google-chrome`.
- 그다음 0.5초를 쉰다.

YAML 러너는 스펙의 `reset_before`가 참일 때(기본값) 각 스펙 전에 리셋한다. `oculix run`과 MCP `run_task`는 리셋하지 않는다.

## 4. 화면 캡처와 입력

### 4.1 캡처

컨테이너 안 파이썬이 `libX11`로 루트 윈도우 전체를 `ZPixmap`으로 읽는다. 픽셀은 BGRX로 넘어오고, Oculix가 RGB PNG로 바꾼다. 가로 스트라이드가 `width * 4`가 아니면 행 단위로 잘라 낸다. 전송은 `width`, `height`(각 4바이트 빅엔디안) 뒤에 zlib 압축한 픽셀이다.

좌표의 원점은 캡처 이미지의 왼쪽 위다. 모델에게 알려 주는 크기는 요청한 `VNC_RESOLUTION`이 아니라, 이번 캡처의 실제 루트 윈도우 크기다.

직전 액션이 클릭 좌표를 남기면, 모델에게 가는 PNG와 스텝 파일에는 빨간 원(반지름 12px)과 십자가가 그려진다. 기준점은 다음과 같다.

| 직전 액션 | 과녁 |
| --- | --- |
| `click`, `double_click`, `right_click` | `(x, y)` |
| `drag` | `(end_x, end_y)` |
| 그 외 | 없음 |

`oculix screenshot`과 MCP `desktop_screenshot`은 과녁 없는 원본 PNG를 저장한다.

### 4.2 입력

모든 포인터 동작은 `mousemove --sync` 뒤에 온다. 실행 뒤 대기는 액션 종류마다 다르다.

| 액션 | xdotool 또는 기타 | 실행 후 대기 |
| --- | --- | --- |
| `click` | `click 1` | 0.4초 |
| `double_click` | `click --repeat 2 --delay 80 1` | 0.4초 |
| `right_click` | `click 3` | 0.4초 |
| `move` | `mousemove --sync` | 0.4초 |
| `drag` | 시작점 `mousedown 1`, 끝점 `mousemove --sync`, `mouseup 1` | 0.4초 |
| `scroll` | 포인터를 `(x, y)`로 옮긴 뒤 버튼 4(위) 또는 5(아래)를 `clicks`번, 간격 40ms | 0.4초 |
| `type` | `type --delay 12 --clearmodifiers -- <text>` | 0.4초 |
| `key` | `key --clearmodifiers <combo>` | 0.4초 |
| `open_url` | 3.3절의 Chrome 래퍼 | 2초 |
| `wait` | 프로세스 없음. 호스트에서 `ms`밀리초 대기 | 그 대기뿐 |
| `finish` | 데스크톱에 아무것도 하지 않음 | 없음 |

`type`은 글자마다 키 이벤트를 보낸다. 조합에 의존하는 IME 입력은 이 경로의 계약이 아니다. `key`의 `combo`는 xdotool 키 이름이다. 프롬프트가 예로 드는 값은 `Return`, `Tab`, `ctrl+l`, `Escape`다.

`xdotool`이 0이 아닌 코드로 끝나면 `RuntimeError`다. `AgentLoop`는 이 예외를 삼키지 않는다. CLI는 트레이스백으로 끝나고, MCP `run_task`만 예외를 잡아 실패 결과로 바꾼다. 그 실패 결과의 `steps`는 비어 있다. 이미 쓰인 `step_NN.png`는 디스크에 남는다.

## 5. 액션 스키마

모델과 `desktop_action`이 만드는 값은 같은 Pydantic 모델이다. 타입별로 필요한 필드는 다음과 같다.

| `type` | 필수 필드 | 제약 |
| --- | --- | --- |
| `click`, `double_click`, `right_click`, `move`, `scroll` | `x`, `y` | 0 이상 |
| `drag` | `x`, `y`, `end_x`, `end_y` | 0 이상 |
| `scroll` | 위의 좌표 | `direction`은 `up` 또는 `down`(기본 `down`). `clicks`는 1–50, 기본 3 |
| `type` | `text` | 빈 문자열 불가 |
| `key` | `combo` | 비어 있으면 안 됨 |
| `open_url` | `url` | 비어 있으면 안 됨 |
| `wait` | 없음 | `ms` 기본 1000, 범위 50–30000 |
| `finish` | `passed` | `summary`가 없으면 성공 시 `Completed`, 실패 시 `Failed` |

모든 액션은 선택 필드 `thought`를 가질 수 있다. 실행기는 `thought`를 데스크톱에 전달하지 않고, 기록과 프롬프트에만 남긴다.

## 6. 모델에게 가는 맥락

시스템 프롬프트는 매 턴 실제 이미지 크기로 포맷된다. 모델에게 고정으로 알리는 규칙은 다음과 같다.

- JSON 오브젝트 하나만 반환한다.
- 좌표는 그 이미지의 픽셀이다. `(0, 0)`이 왼쪽 위, `(width - 1, height - 1)`이 오른쪽 아래다.
- 빨간 과녁은 직전 클릭 위치다.
- URL로 처음 이동할 때는 주소창을 누르기보다 `open_url`을 쓴다.
- 페이지나 앱이 아직 뜨는 중이면 `wait`를 쓴다.
- `finish`의 `passed: true`는 목표와 assertion이 화면에 보일 때만 고른다. 막히면 `passed: false`다.

유저 턴에는 목표, assertion 목록, `Step: n/max`, 최근 액션 최대 6개의 JSON이 들어간다. 그와 별도로 최근 3스텝의 스크린샷(과녁이 그려진 PNG)을 이미지로 붙인다. 그 뒤에 이번 스크린샷이 온다.

프로바이더 공통 생성 설정은 temperature 0.1, 타임아웃 60초다.

| 프로바이더 | 기본 모델 | 호출 | JSON을 받는 방식 |
| --- | --- | --- | --- |
| `gemini` | `gemini-2.5-flash` | `generateContent` | `responseMimeType: application/json` |
| `openai` | `gpt-4o-mini` | `/v1/chat/completions`. `OPENAI_BASE_URL`로 베이스를 바꿀 수 있다 | `response_format: json_object` |
| `anthropic` | `claude-sonnet-4-20250514` | Messages API, `max_tokens` 512 | 프롬프트와 응답 파서 |
| `openrouter` | `google/gemini-2.5-flash` | OpenAI 호환 `https://openrouter.ai/api/v1`. `OPENROUTER_BASE_URL`로 바꿀 수 있다 | `response_format: json_object` |

응답 파서는 펜스 안 JSON을 먼저 보고, 없으면 본문에서 첫 `{`부터 마지막 `}`까지를 파싱한 뒤 액션 스키마로 검증한다.

`OCULIX_PROVIDER`가 비어 있으면 키가 있는 쪽을 `gemini` → `anthropic` → `openai` → `openrouter` 순으로 고른다. 키가 하나도 없으면 기동 시점에 실패한다. 각 프로바이더 키는 `GEMINI_API_KEY` 또는 `GOOGLE_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`다.

OpenRouter 요청에는 `X-Title: Oculix`가 붙는다. `OPENROUTER_REFERER`가 있으면 `HTTP-Referer`도 붙는다. `OCULIX_REASONING`은 OpenRouter 요청의 `reasoning` 객체로만 전달된다. `none` 같은 단어는 `{"effort": "none"}`이 되고, `{`로 시작하면 JSON 오브젝트여야 한다. 다른 프로바이더에는 이 변수가 있어도 빠진다.

### 6.1 재시도

한 스텝의 VLM 호출은 실패하면 같은 캡처로 다시 호출한다. 재시도 상한은 3번(최초 포함 4회)이고, 대기 시간은 1초, 2초, 4초이며 8초를 넘지 않는다.

다시 시도하는 실패:

- 네트워크 전송 오류
- HTTP 408, 409, 429, 그리고 500 이상
- 액션 JSON으로 파싱되거나 스키마 검증을 통과하지 못한 응답

그 외(HTTP 400, 401, 404, 키 없음 같은 런타임 오류)는 즉시 실패다.

루프 안의 VLM 실패는 예외로 올라가지 않고 `passed: false` 결과가 된다. `error`와 `summary`에 스텝 번호와 시도 횟수가 들어간다. 그 스텝은 `steps`에 추가되지 않는다. 재시도했던 내용은 `vlm_retries`와 `vlm_retry_log`에 남는다.

에러 문자열에는 요청 URL을 넣지 않는다. Gemini는 키를 쿼리로 보내므로, URL이 결과에 섞이면 키가 샌다.

## 7. 진입점

### 7.1 CLI

`oculix` 서브커맨드. `up`, `down`, `reset`, `screenshot`, `run`, `test`는 같은 컨테이너 옵션을 받는다.

| 옵션 | 기본값 | 환경 변수로 덮어쓰기 |
| --- | --- | --- |
| `--name` | `oculix-desktop` | CLI에서는 없음. MCP는 `OCULIX_CONTAINER` |
| `--image` | `xfce-novnc:latest` | CLI에서는 없음. MCP는 `OCULIX_IMAGE` |
| `--port` | `6080` | CLI에서는 없음. MCP는 `OCULIX_PORT` |
| `--resolution` | `1280x800` | CLI에서는 없음. MCP는 `OCULIX_RESOLUTION` |

| 명령 | 동작 | 종료 코드 |
| --- | --- | --- |
| `up` | 컨테이너를 준비하고 live view URL을 출력한다 | 0. 기동 실패는 예외 |
| `down` | `docker stop` | 0 |
| `reset` | 3.5절 | 0 |
| `screenshot --out` | 원본 PNG 저장. 기본 경로는 `screenshot.png` | 0 |
| `run GOAL` | 자율 루프. `--url`, `--max-steps`(기본 20), `--provider`, `--model` | 성공 0, 실패 1. 결과 JSON을 stdout에 찍는다 |
| `test SPEC.yaml ...` | 스펙을 순서대로 실행하고 리포트를 쓴다. `--out-dir`, `--provider`, `--model` | 전부 성공이면 0, 하나라도 실패면 1 |
| `mcp` | stdio MCP 서버. 컨테이너 플래그를 받지 않고 환경 변수만 본다 | 서버가 끝날 때 0 |

### 7.2 MCP

서버 이름은 `oculix`다. 도구는 다섯 개다.

`run_task(goal, url=None, assertions=None, max_steps=20)`  
자율 루프를 실행하고 `RunResult`와 같은 딕셔너리를 반환한다. 키 없음, Docker 실패, VLM 실패, 실행 중 예외는 모두 `passed: false`와 `error`로 돌아간다. MCP 클라이언트가 예외 본문을 버리는 경우가 있어 이렇게 만든다. 루프 도중 예외로 빠진 경우 반환 딕셔너리의 `steps`는 비고, `duration_sec`는 0이다.

`desktop_screenshot()`  
컨테이너를 준비한 뒤 원본 PNG를 `artifacts/mcp/screen-<UTC타임스탬프>.png`에 쓰고, `screenshot`, `width`, `height`, `live_view_url`을 반환한다. 이미지 바이트 자체는 도구 결과에 넣지 않는다.

`desktop_action(type, x, y, end_x, end_y, direction, clicks, text, combo, url, ms)`  
액션 하나를 검증하고 실행한다. 반환은 `executed`와 `live_view_url`이다. 검증 실패와 `xdotool` 실패는 이 도구 밖으로 예외가 나간다. `run_task`와 달리 실패 딕셔너리로 감싸지 않는다.

`get_live_view_url()`  
컨테이너를 준비하고 URL 문자열을 반환한다.

`reset_desktop()`  
3.5절을 실행하고 `Reset completed for <container>`를 반환한다.

live view URL 형식은 다음과 같다.

```text
http://localhost:<port>/vnc.html?autoconnect=true&resize=scale
```

같은 X 디스플레이를 사람과 에이전트가 동시에 쓴다. 사람이 noVNC에서 마우스를 움직이면 그 입력도 세션에 들어가고, 에이전트는 그 사실을 따로 잠그거나 기록하지 않는다.

### 7.3 YAML E2E 스펙

`oculix test`가 읽는 파일은 매핑 하나다. `name`이 없으면 파일 이름을 쓴다.

| 필드 | 기본값 | 의미 |
| --- | --- | --- |
| `name` | 파일 stem | 리포트 제목이자 산출물 디렉터리 이름 |
| `goal` | 필수 | 모델에게 주는 목표 |
| `url` | 없음 | 루프 시작 전에 여는 URL |
| `assertions` | `[]` | `passed: true` 전에 화면으로 확인하라고 프롬프트에 적는 문장 |
| `max_steps` | 20 | 1–100 |
| `reset_before` | `true` | 이 스펙 전에 3.5절을 실행한다 |

여러 파일을 넘기면 한 데스크톱과 한 모델 클라이언트에서 순서대로 돈다. 스위트 성공은 모든 스펙의 `passed`가 참인 경우다.

`examples/duckduckgo-search.yaml`은 이 스키마의 예다. DuckDuckGo를 열고 `xfce desktop`을 검색한 뒤, 결과가 보이는지 모델이 판단한다. 최대 10스텝이고 시작 전에 리셋한다.

## 8. 결과와 파일

### 8.1 `RunResult`

`oculix run`의 stdout, MCP `run_task`의 반환값, `result.json`의 각 `run`이 같은 형태다.

| 필드 | 의미 |
| --- | --- |
| `goal` | 입력 목표 |
| `passed` | `finish.passed`. 루프가 `finish` 없이 끝나면 거짓 |
| `summary` | `finish.summary`, 또는 실패 이유 |
| `steps_count` | `steps` 길이 |
| `steps[]` | `step`, `action`(빈 필드 제외), `screenshot` 경로 |
| `artifact_dir` | 스텝 PNG가 있는 디렉터리 |
| `live_view_url` | 7.2절의 URL |
| `duration_sec` | 소수점 둘째 자리까지의 경과 초 |
| `error` | VLM이 회복하지 못했을 때의 설명. 정상 종료면 `null` |
| `vlm_retries` | 재시도 횟수 |
| `vlm_retry_log` | `step N attempt M: ...` 문자열 목록 |

`max_steps` 소진은 `passed: false`이지만 `error`는 `null`이다. `error`는 VLM 호출이 더 이상 진행할 수 없을 때 채워진다.

스텝 PNG 파일 이름은 `step_01.png`부터다. 내용물은 모델이 본 이미지라서, 직전 클릭이 있으면 과녁이 들어 있다. 기본 디렉터리는 `artifacts/run-<UTC yyyymmdd-HHMMSS>/`다. YAML은 `<out>/<spec name>/` 아래에 쓴다.

### 8.2 스위트 산출물

`--out-dir`이 없으면 `artifacts/suite-<UTC yyyymmdd-HHMMSS>/`다.

- `result.json`: `passed`, `total`, `passed_count`, 그리고 스펙 원문과 `RunResult`를 짝지은 `results`.
- `report.html`: 스펙마다 PASS/FAIL, 목표, 요약, 경과 시간, 스텝 수, 액션 JSON, 인라인 base64 스크린샷. 외부 파일을 열지 않아도 된다.

## 9. 이 버전이 맡지 않는 일

지금 코드의 경계다.

- DOM, 접근성 트리, Chrome DevTools Protocol은 쓰지 않는다. 관찰은 루트 윈도우 픽셀뿐이다.
- assertion을 코드로 평가하지 않는다. 통과는 모델의 `finish.passed`다.
- 이미지를 빌드하거나 레지스트리에서 받아 오는 명령은 없다.
- CLI와 MCP는 VNC 비밀번호를 설정하지 않는다. 6080에 도달할 수 있는 주체는 데스크톱을 볼 수 있다. 이미지 README와 같이, 그 포트를 신뢰하지 않는 네트워크에 공개하는 구성은 이 스펙의 사용 방식이 아니다.
- 컨테이너를 여러 개 조율하지 않는다. 같은 이름은 곧 같은 데스크톱이다.
- 리셋은 브라우저 프로필과 터미널 프로세스를 지운다. XFCE 세션, 패널 설정, 컨테이너 재생성은 하지 않는다.
- 볼륨을 마운트하지 않는다. `docker stop` 이후의 홈 디렉터리 상태는 다음 기동에 없다.
- `type`으로 IME 조합 입력을 보장하지 않는다.
- 사람의 noVNC 조작과 에이전트 입력을 직렬화하지 않는다.

## 10. 설정 한눈에 보기

MCP와 `create_vlm_client`가 읽는 환경 변수다. CLI의 컨테이너 옵션은 7.1절 표가 우선하고, 모델 관련 변수는 `run`과 `test`에도 적용된다. `--provider`와 `--model`은 환경 변수보다 앞선다.

| 변수 | 적용 | 기본 또는 동작 |
| --- | --- | --- |
| `OCULIX_CONTAINER` | MCP | `oculix-desktop` |
| `OCULIX_IMAGE` | MCP | `xfce-novnc:latest` |
| `OCULIX_PORT` | MCP | `6080` |
| `OCULIX_RESOLUTION` | MCP | `1280x800` → `VNC_RESOLUTION` |
| `OCULIX_PROVIDER` | 루프 | 비어 있으면 키로 자동 선택 |
| `OCULIX_MODEL` | 루프 | 프로바이더 기본 모델 |
| `OCULIX_REASONING` | OpenRouter | 비어 있으면 `reasoning` 필드를 보내지 않음 |
| `OPENAI_BASE_URL` | OpenAI | `https://api.openai.com/v1` |
| `OPENROUTER_BASE_URL` | OpenRouter | `https://openrouter.ai/api/v1` |
| `OPENROUTER_REFERER` | OpenRouter | 있으면 `HTTP-Referer` |

이미지 쪽이 받는 값 중 Oculix가 실제로 넘기는 것은 `VNC_RESOLUTION`뿐이다. `VNC_PASSWORD`는 `DockerDesktop`을 직접 구성할 때만 넘긴다.
