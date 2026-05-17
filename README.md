# Homework Telegram Bot

텔레그램 주제방에 올라온 이벤트/숙제 공지를 AI로 분석해 저장하고, 마감일 기준으로 조회/알림을 제공하는 개인 자동화 봇입니다.

## 주요 기능

- 입력용 텔레그램 주제의 공지 자동 분석/저장
- 전체 숙제 / 오늘 마감 / 마감 임박 조회
- AMA 시작 10분 전 알림
- 원문 메시지 링크 연결
- 완료/삭제 확인 버튼
- 중복 링크 감지
- 정형 입력은 API 없이 저장

## 기술 스택

- Python
- python-telegram-bot
- OpenAI Responses API
- python-dotenv
- JSON file storage

## 설치 방법

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python main.py
```

`.env` 파일을 만든 뒤 실제 텔레그램 봇 토큰, OpenAI API 키, 사용할 채팅방과 주제 ID를 채워 실행합니다.

## 환경변수

- `TELEGRAM_BOT_TOKEN`: BotFather에서 발급받은 텔레그램 봇 토큰
- `OPENAI_API_KEY`: OpenAI API 키
- `OPENAI_MODEL`: 공지 분석에 사용할 OpenAI 모델
- `HOMEWORK_CHAT_ID`: 봇이 동작할 텔레그램 그룹 또는 슈퍼그룹 ID
- `HOMEWORK_INPUT_THREAD_IDS`: 공지를 수집할 입력 주제 ID 목록
- `HOMEWORK_OUTPUT_THREAD_ID`: 조회와 알림을 보낼 출력 주제 ID
- `MORNING_REMINDER_TIME`: 오전 알림 시간
- `AFTERNOON_REMINDER_TIME`: 오후 알림 시간
- `REMINDER_TIMEZONE`: 알림 기준 시간대
- `DEBUG_LOGS`: 디버그 로그 출력 여부 (`1`이면 활성화)

## 보안 안내

실제 `.env`, `data/`, 세션 파일, 로그 파일은 저장소에 포함하지 않습니다. 공개 저장소에는 `.env.example`만 제공하며, 실제 API 키, 텔레그램 토큰, 개인 채팅방 ID, 내부 메시지 링크, 개인 데이터는 커밋하지 않습니다.

## 사용 예시

1. 입력 주제에 이벤트 공지를 포워딩합니다.
2. 출력 주제에서 `숙제`, `오늘 숙제`, `마감 임박` 명령을 사용해 저장된 항목을 조회합니다.
3. 완료 또는 삭제 버튼으로 항목 상태를 관리합니다.
