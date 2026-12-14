# rosbag_picker

터미널에서 ROS 2 토픽을 골라 `ros2 bag record`를 실행하는 curses 도구입니다.
파일 하나(`rosbag_picker.py`)이고 Python 표준 라이브러리만 씁니다.

![토픽 선택 화면](images/main.png)

## 주요 기능

### 대역폭 측정 (`m`)
선택한 토픽을 3초간 구독해 Hz와 초당 바이트를 색으로 구분해 보여 줍니다.

![측정 결과](images/measure.png)

### 녹화 전 확인 (`Enter`)
저장 경로, 최종 명령, 시간당 예상 용량, 남은 디스크 공간을 확인하고 시작합니다.

![확인 화면](images/confirm.png)

### 이력과 프리셋 (`h`, `p`)
녹화한 조합이 이력에 남고, 이름을 붙이면 위에 고정됩니다.

![이력 화면](images/history.png)

불러온 토픽 중 지금 없는 것은 선택에 남긴 채 아래에 빨간색으로 표시합니다.

![없는 토픽 표시](images/missing.png)

### 타입별 선택 (`T`)

![타입별 선택](images/types.png)

### 녹화 옵션 (`x`)

![녹화 옵션](images/options.png)

## 요구 사항

- Python 3, `ros2` 명령(ROS 2 Humble에서 사용)
- 녹화할 토픽의 메시지 패키지를 source한 셸. 타입을 읽지 못하는 토픽이 하나라도 있으면 레코더 전체가 중단됩니다.
- `m` 측정은 `rclpy`가 필요합니다.

## 실행

```bash
source /opt/ros/humble/setup.bash
source <워크스페이스>/install/setup.bash
python3 rosbag_picker.py                    # 선택 후 녹화
python3 rosbag_picker.py -n                 # 실행하지 않고 명령만 출력 (이력은 저장됨)
python3 rosbag_picker.py -- -s mcap -d 600  # "--" 뒤는 ros2 bag record에 그대로 전달
```

alias 예:

```bash
alias rosbag_picker='python3 /path/to/rosbag_picker/rosbag_picker.py'
```

## 조작

| 키 | 동작 |
|---|---|
| ↑/↓, j/k, PgUp/PgDn, g/G, 휠 | 이동 |
| Space | 선택/해제 (그룹이면 하위 전체) |
| a / n | 보이는 토픽 전체 선택·해제 / 모두 해제 |
| T | 메시지 타입별 선택 |
| ← / → | 접기 / 펼치기 |
| e / E | 전체 펼치기 / 접기 |
| t | 트리 ↔ 평면 |
| / | 필터 (적용 중에 다시 누르면 해제) |
| s | 선택한 것만 보기 |
| m | 선택 토픽의 Hz·대역폭 3초 측정 |
| o | 출력 경로/이름 |
| x | 녹화 옵션 |
| p | 현재 선택을 프리셋으로 저장 |
| h | 이력·프리셋 (Enter 불러오기, p 이름/핀, d 삭제) |
| r | 토픽 목록 새로고침 |
| Enter | 확인 화면 |
| ? / q | 도움말 / 종료 |

마우스는 체크박스(선택), `+`/`-`(접기), `[pin]` 버튼, 휠만 동작합니다.

### 확인 화면

`o` 파일 이름, `d` 디렉터리, `t` 타임스탬프 접미사, `Enter`/`y` 녹화, `n`/`Esc` 뒤로.
저장 경로와 남은 디스크 용량을 보여 주며, 이미 있는 경로면 시작하지 않습니다.

## 표시

- `[✓]` 선택, `[-]` 일부 선택
- 그룹 줄의 `(선택/전체)`, `!N`(무거운 토픽 수)
- 무거운 토픽: `Image`, `CompressedImage`, `PointCloud2` 타입이거나 측정값 300KB/s 이상
- 측정 색: 회색 no data, 기본색 1KB/s 미만, 노랑 1KB/s 이상, 주황 300KB/s 이상, 빨강 1MB/s 이상 또는 `type n/a`
- 맨 아래 빨간 구역: 선택돼 있지만 지금은 없는 토픽. 녹화 중에 생기면 그때부터 기록됩니다.

## 녹화 옵션 (x)

저장 형식(sqlite3/mcap), 시간·크기 분할, 압축(file/message, zstd), 캐시 크기,
시작 시 직전 기록 불러오기, 파일 이름에 타임스탬프 붙이기.
mcap은 `rosbag2_storage_mcap` 플러그인이 있어야 합니다.

## 저장 파일

`~/.config/rosbag_picker/` (`XDG_CONFIG_HOME`이 있으면 그 아래)

- `history.json`: 이력과 프리셋. 이름 없는 이력은 최근 30개만 남고, 이름 붙인 프리셋은 유지됩니다.
- `settings.json`: 녹화 옵션과 직전 녹화 기록
