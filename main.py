import os
import re
import json
import asyncio
import html
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from openai import OpenAI
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReactionTypeEmoji
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, CallbackQueryHandler, filters


load_dotenv(override=True)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5.4-mini")

# 같은 텔레그램 그룹 안에서 주제(topic)를 나눠 사용한다.
# .env 예시:
# HOMEWORK_CHAT_ID=-예시 아이디
# HOMEWORK_INPUT_THREAD_IDS=예시 스레드 번호
# HOMEWORK_OUTPUT_THREAD_ID=1157
HOMEWORK_CHAT_ID_TEXT = os.getenv("HOMEWORK_CHAT_ID", "").strip()
HOMEWORK_INPUT_THREAD_IDS_TEXT = os.getenv("HOMEWORK_INPUT_THREAD_IDS", "").strip()
HOMEWORK_OUTPUT_THREAD_ID_TEXT = os.getenv("HOMEWORK_OUTPUT_THREAD_ID", "").strip()
MORNING_REMINDER_TIME_TEXT = os.getenv("MORNING_REMINDER_TIME", "09:00").strip()
AFTERNOON_REMINDER_TIME_TEXT = os.getenv("AFTERNOON_REMINDER_TIME", "18:00").strip()
REMINDER_TIMEZONE = os.getenv("REMINDER_TIMEZONE", "Asia/Seoul").strip()


def parse_int_or_none(value: str):
    value = value.strip()

    if not value:
        return None

    try:
        return int(value)
    except ValueError:
        return None


def parse_thread_ids(value: str):
    thread_ids = []

    for item in value.split(","):
        item = item.strip()

        if not item:
            continue

        try:
            thread_ids.append(int(item))
        except ValueError:
            continue

    return thread_ids

def parse_hhmm(value: str, default_hour: int, default_minute: int = 0):
    """
    '09:00' 같은 HH:MM 문자열을 datetime.time으로 변환한다.
    잘못된 값이면 기본 시간을 사용한다.
    """
    try:
        hour_text, minute_text = value.split(":", 1)
        hour = int(hour_text)
        minute = int(minute_text)

        if hour < 0 or hour > 23:
            raise ValueError

        if minute < 0 or minute > 59:
            raise ValueError

        return time(hour=hour, minute=minute)
    except Exception:
        return time(hour=default_hour, minute=default_minute)

HOMEWORK_CHAT_ID = parse_int_or_none(HOMEWORK_CHAT_ID_TEXT)
HOMEWORK_INPUT_THREAD_IDS = parse_thread_ids(HOMEWORK_INPUT_THREAD_IDS_TEXT)
HOMEWORK_OUTPUT_THREAD_ID = parse_int_or_none(HOMEWORK_OUTPUT_THREAD_ID_TEXT)
MORNING_REMINDER_TIME = parse_hhmm(MORNING_REMINDER_TIME_TEXT, 9, 0)
AFTERNOON_REMINDER_TIME = parse_hhmm(AFTERNOON_REMINDER_TIME_TEXT, 18, 0)
REMINDER_TZ = ZoneInfo(REMINDER_TIMEZONE)
DEBUG_LOGS = os.getenv("DEBUG_LOGS", "0").strip() == "1"


def debug_log(*args):
    if DEBUG_LOGS:
        print(*args)


openai_client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

DATA_DIR = "data"
HOMEWORK_FILE = os.path.join(DATA_DIR, "homework.json")


def ensure_data_file():
    os.makedirs(DATA_DIR, exist_ok=True)

    if not os.path.exists(HOMEWORK_FILE):
        with open(HOMEWORK_FILE, "w", encoding="utf-8") as f:
            json.dump([], f, ensure_ascii=False, indent=2)


def load_homeworks():
    ensure_data_file()

    with open(HOMEWORK_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_homeworks(homeworks):
    ensure_data_file()

    with open(HOMEWORK_FILE, "w", encoding="utf-8") as f:
        json.dump(homeworks, f, ensure_ascii=False, indent=2)


def build_message_link(update: Update):
    chat = update.effective_chat
    message = update.effective_message

    if not chat or not message:
        return None

    # 공개방/공개채널: https://t.me/username/message_id
    if chat.username:
        return f"https://t.me/{chat.username}/{message.message_id}"

    # 비공개 슈퍼그룹/채널: https://t.me/c/internal_id/message_id
    # Telegram chat_id 예: -1001234567890 → internal_id: 1234567890
    chat_id_str = str(chat.id)

    if chat_id_str.startswith("-100"):
        internal_id = chat_id_str[4:]
        return f"https://t.me/c/{internal_id}/{message.message_id}"

    return None


def is_homework_input_topic(update: Update):
    """
    숙제 원문을 자동 저장할 입력용 주제인지 확인한다.
    예: A주제, B주제
    """
    if HOMEWORK_CHAT_ID is None:
        return False

    chat = update.effective_chat
    message = update.effective_message

    if not chat or not message:
        return False

    if chat.id != HOMEWORK_CHAT_ID:
        return False

    return message.message_thread_id in HOMEWORK_INPUT_THREAD_IDS


def is_homework_output_topic(update: Update):
    """
    숙제 목록을 보여줄 출력용 주제인지 확인한다.
    예: C주제
    """
    if HOMEWORK_CHAT_ID is None or HOMEWORK_OUTPUT_THREAD_ID is None:
        return False

    chat = update.effective_chat
    message = update.effective_message

    if not chat or not message:
        return False

    if chat.id != HOMEWORK_CHAT_ID:
        return False

    return message.message_thread_id == HOMEWORK_OUTPUT_THREAD_ID


# 예전 함수명을 쓰는 코드가 있어도 깨지지 않게 별칭으로 둔다.
def is_homework_input_scope(update: Update):
    return is_homework_input_topic(update)


def format_scope_info(update: Update):
    chat = update.effective_chat
    message = update.effective_message

    chat_id = chat.id if chat else "알 수 없음"
    thread_id = message.message_thread_id if message else None

    if thread_id is None:
        thread_text = "없음"
    else:
        thread_text = str(thread_id)

    input_check = is_homework_input_topic(update)
    output_check = is_homework_output_topic(update)

    return (
        "현재 방 정보\n\n"
        f"chat_id: {chat_id}\n"
        f"thread_id: {thread_text}\n\n"
        "현재 코드가 읽은 .env 설정\n"
        f"HOMEWORK_CHAT_ID={HOMEWORK_CHAT_ID}\n"
        f"HOMEWORK_INPUT_THREAD_IDS={HOMEWORK_INPUT_THREAD_IDS}\n"
        f"HOMEWORK_OUTPUT_THREAD_ID={HOMEWORK_OUTPUT_THREAD_ID}\n\n"
        "현재 주제 판별 결과\n"
        f"입력 주제 여부: {input_check}\n"
        f"출력 주제 여부: {output_check}\n\n"
        "목표 설정 예시\n"
        "HOMEWORK_CHAT_ID=-1234568790\n"
        "HOMEWORK_INPUT_THREAD_IDS=3\n"
        "HOMEWORK_OUTPUT_THREAD_ID=1157"
    )


async def mark_message_saved(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    숙제가 성공적으로 저장됐을 때 원문 메시지에 반응을 남긴다.
    입력용 주제에서는 봇이 답장하지 않으므로, 이 반응으로 저장 성공을 표시한다.

    텔레그램 그룹의 반응 설정에 따라 특정 이모지는 실패할 수 있어서
    ✅ → 👍 → 👀 순서로 시도한다.
    """
    if not update.effective_chat or not update.effective_message:
        return

    for emoji in ["✨", "👍", "👀"]:
        try:
            await context.bot.set_message_reaction(
                chat_id=update.effective_chat.id,
                message_id=update.effective_message.message_id,
                reaction=[ReactionTypeEmoji(emoji=emoji)],
                is_big=False,
            )
            return
        except Exception as e:
            debug_log(f"[reaction failed] emoji={emoji} error={e}")
            continue

    return


def normalize_homework_title(ai_data: dict, source_text: str):
    """
    AI가 제목에 원문 문장을 길게 넣었을 때, project/event_type 기준으로 짧은 제목으로 보정한다.
    """
    raw_title = (ai_data.get("title") or "").strip()
    project = (ai_data.get("project") or "").strip()
    event_type = (ai_data.get("event_type") or "기타").strip()

    if project in ["", "알 수 없음"]:
        match = re.search(r"Project\s*:\s*([^\n]+)", source_text, re.IGNORECASE)
        if match:
            project = match.group(1).strip()
            # Challenge/Weekly 같은 부가 단어가 붙은 경우 첫 단어를 프로젝트명으로 우선 사용
            project = project.split()[0]

    # 제목이 너무 길거나 제출 문장/공지 문장처럼 보이면 재구성
    looks_like_sentence = (
        len(raw_title) > 35
        or "submit" in raw_title.lower()
        or "deadline" in raw_title.lower()
        or "http" in raw_title.lower()
        or "write a" in raw_title.lower()
        or "create a" in raw_title.lower()
    )

    if raw_title and not looks_like_sentence:
        return raw_title

    if not project:
        project = "알 수 없음"

    mapping = {
        "글쓰기": "글쓰기",
        "AMA": "AMA",
        "AMA 사전질문": "AMA 사전질문",
        "AMA 청취": "AMA 청취",
        "AMA 리캡": "AMA 리캡",
        "초대": "초대 이벤트",
        "입장": "입장 이벤트",
        "퀴즈": "퀴즈",
        "포커": "포커",
    }

    suffix = mapping.get(event_type, "숙제")
    return f"{project} {suffix}"


def parse_manual_homework(text: str):
    """
    API 없이 테스트하기 위한 임시 입력 형식.

    지원 형식 1:
    프로젝트: DAC
    제목: DAC AMA 리캡
    마감: 2026-05-08 21:00
    보상: 커피 기프티콘 등
    종류: 텔레그램

    지원 형식 2:
    DAC / DAC AMA 리캡 / 5월 8일 9시까지 / 커피 기프티콘 등

    지원 형식 3:
    DAC
    DAC AMA 리캡
    5월 8일 9시까지
    커피 기프티콘 등
    """

    # 기존 상세 입력 형식
    if ":" in text:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        data = {}

        for line in lines:
            if ":" not in line:
                continue

            key, value = line.split(":", 1)
            data[key.strip()] = value.strip()

        required = ["프로젝트", "제목", "마감", "보상"]

        if all(key in data for key in required):
            return {
                "project": data.get("프로젝트"),
                "title": data.get("제목"),
                "deadline": data.get("마감"),
                "reward": data.get("보상"),
                "source_type": data.get("종류", "텔레그램"),
            }

    # 슬래시 간편 입력 형식
    # URL의 https:// 같은 슬래시와 충돌하지 않도록 한 줄 입력일 때만 사용한다.
    if "\n" not in text and "/" in text:
        parts = [part.strip() for part in text.split("/") if part.strip()]

        if len(parts) >= 4:
            return {
                "project": parts[0],
                "title": parts[1],
                "deadline": parts[2],
                "reward": parts[3],
                "source_type": parts[4] if len(parts) >= 5 else "텔레그램",
            }

    # 줄바꿈 간편 입력 형식
    lines = [line.strip() for line in text.splitlines() if line.strip()]

    if len(lines) >= 4:
        return {
            "project": lines[0],
            "title": lines[1],
            "deadline": lines[2],
            "reward": lines[3],
            "source_type": lines[4] if len(lines) >= 5 else "텔레그램",
        }

    return None


def looks_like_homework_text(text: str):
    """
    프로젝트명을 하드코딩하지 않고 원문 구조만 보고
    숙제/이벤트/참여 과제 가능성을 점수화한다.
    """
    lower = text.lower()
    score = 0
    reasons = []

    action_keywords = [
        "참여 방법", "이벤트 참여", "미션", "챌린지", "작성", "제출",
        "구글폼", "폼 작성", "폼 제출", "링크 제출", "url 제출",
        "댓글로 제출", "댓글 제출", "트윗", "tweet", "post",
        "팔로우", "follow", "리트윗", "retweet", "인용", "quote",
        "후기", "리뷰", "가입", "회원가입", "입장", "join",
        "사전등록", "등록", "신청", "인증", "참여", "submit"
    ]

    reward_keywords = [
        "보상", "리워드", "reward", "상금", "상품", "경품", "추첨",
        "당첨", "usd", "$", "usdt", "xp", "point", "포인트",
        "energy", "nft", "wl", "화이트리스트", "역할", "role",
        "쿠폰", "바우처", "기프티콘", "치킨", "커피", "배민"
    ]

    time_keywords = [
        "마감", "기간", "일정", "까지", "자정", "오늘", "내일",
        "이번 주", "주차", "매주", "발표", "추첨",
        "kst", "utc", "est", "edt", "pst", "pdt",
        "ama 일정", "라이브", "live", "stage", "스테이지"
    ]

    event_keywords = [
        "ama", "퀴즈", "quiz", "포커", "poker", "이벤트",
        "event", "campaign", "캠페인", "airdrop", "에어드랍"
    ]

    date_patterns = [
        r"\d{1,2}/\d{1,2}",
        r"\d{1,2}\s*월\s*\d{1,2}\s*일",
        r"\d{1,2}:\d{2}",
        r"\d{4}-\d{2}-\d{2}",
        r"<t:\d+:[fFrR]>"
    ]

    if any(k.lower() in lower for k in action_keywords):
        score += 2
        reasons.append("참여 행동 키워드")

    if any(k.lower() in lower for k in reward_keywords):
        score += 2
        reasons.append("보상 키워드")

    if any(k.lower() in lower for k in time_keywords):
        score += 1
        reasons.append("시간/기간 키워드")

    if any(k.lower() in lower for k in event_keywords):
        score += 1
        reasons.append("이벤트 키워드")

    if any(re.search(pattern, text, re.IGNORECASE) for pattern in date_patterns):
        score += 2
        reasons.append("날짜/시간 패턴")

    urls = extract_urls(text)
    if urls and any(k in lower for k in ["폼", "form", "제출", "등록", "사전등록", "댓글", "url", "링크"]):
        score += 2
        reasons.append("링크 + 제출/등록 구조")

    return score >= 3, reasons


def clean_forwarded_first_line(text: str):
    """텔레그램 내보내기/포워딩 앞머리를 제거하고 첫 제목 줄을 뽑는다."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "숙제"

    first = lines[0]
    # 예: [2026-05-11 오후 7:43] 이름: 제목
    first = re.sub(r"^\[[^\]]+\]\s*[^:：]{0,80}[:：]\s*", "", first).strip()
    first = re.sub(r"^[\s☑️✅🔥📱✨💰📝🔗🇰🇷\-•]+", "", first).strip()
    return first or "숙제"


def infer_project_from_text(text: str):
    """프로젝트명을 최대한 범용적으로 추정한다. 실패하면 '알 수 없음'."""
    title = clean_forwarded_first_line(text)

    # 한글/영문 제목에서 첫 영문 프로젝트 후보를 우선 추출
    candidates = re.findall(r"\b[A-Z][A-Za-z0-9]{2,}\b", title + "\n" + text)
    stopwords = {
        "AMA", "KST", "UTC", "EST", "EDT", "PST", "PDT", "USD", "USDT",
        "NFT", "WL", "RWA", "AI", "URL", "CEO", "DK", "X", "DePIN"
    }
    for candidate in candidates:
        if candidate.upper() not in stopwords:
            return candidate

    # 영문 후보가 없으면 제목의 앞쪽 단어를 프로젝트 비슷하게 사용
    title = re.sub(r"(이벤트|챌린지|참여하기|글쓰기|숙제|공지)$", "", title).strip()
    if title:
        return title.split()[0][:30]

    return "알 수 없음"


def infer_deadline_from_text(text: str):
    """범용 fallback용 마감/일정 추정. 명확하지 않으면 빈 문자열."""
    current_year = datetime.now().year

    # 예: 5/11~5/15
    match = re.search(r"(\d{1,2})/(\d{1,2})\s*[~\-–]\s*(\d{1,2})/(\d{1,2})", text)
    if match:
        end_month = int(match.group(3))
        end_day = int(match.group(4))
        return f"{current_year}-{end_month:02d}-{end_day:02d} 23:59", f"{end_month}/{end_day}", "deadline"

    # 예: AMA 일정 : 5/13 20:00 KST
    match = re.search(r"(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})", text)
    if match:
        month = int(match.group(1))
        day = int(match.group(2))
        hour = int(match.group(3))
        minute = int(match.group(4))
        dt = datetime(current_year, month, day, hour, minute)
        deadline_type = "event_time" if re.search(r"ama|라이브|live|스테이지|stage|포커|poker", text, re.IGNORECASE) else "deadline"
        return f"{current_year}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}", f"{month}/{day} {format_time_text(dt)}", deadline_type

    # 예: 5월 17일 24시 / 5월 17일까지
    match = re.search(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일(?:\s*(\d{1,2})\s*시)?", text)
    if match:
        month = int(match.group(1))
        day = int(match.group(2))
        hour_text = match.group(3)
        if hour_text:
            hour = int(hour_text)
            if hour >= 24:
                hour = 23
                minute = 59
            else:
                minute = 0
            dt = datetime(current_year, month, day, hour, minute)
            return f"{current_year}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}", f"{month}/{day} {format_time_text(dt)}", "deadline"
        return f"{current_year}-{month:02d}-{day:02d} 23:59", f"{month}/{day}", "deadline"

    # 주간 챌린지 + 일요일 자정/마감: 다음 일요일 23:59
    if re.search(r"주차|이번 주|매주", text) and re.search(r"일요일|자정|집계|마감", text):
        today = datetime.now().date()
        days_until_sunday = (6 - today.weekday()) % 7
        if days_until_sunday == 0:
            days_until_sunday = 7
        sunday = today + timedelta(days=days_until_sunday)
        return f"{sunday.year}-{sunday.month:02d}-{sunday.day:02d} 23:59", f"{sunday.month}/{sunday.day}", "deadline"

    return "", "", "unknown"


def infer_reward_from_text(text: str):
    """보상 문구를 범용적으로 추정한다."""
    reward_lines = []
    for line in text.splitlines():
        stripped = line.strip(" -•\t")
        if not stripped:
            continue
        if re.search(r"보상|리워드|상금|상품|경품|쿠폰|바우처|치킨|커피|배민|usd|usdt|xp|energy|nft|wl", stripped, re.IGNORECASE):
            reward_lines.append(stripped)

    if not reward_lines:
        return "확인 필요"

    # 너무 길면 앞 4개만
    compact = ", ".join(reward_lines[:4])
    compact = re.sub(r"\s+", " ", compact).strip()
    if len(reward_lines) > 4:
        compact += " 등"
    return compact[:160]


def build_generic_homework_item(text: str, reasons=None):
    """AI가 실패했을 때 프로젝트명 하드코딩 없이 최소 저장 가능한 숙제 item을 만든다."""
    reasons = reasons or []
    first_line = clean_forwarded_first_line(text)
    project = infer_project_from_text(text)
    deadline, display_time, deadline_type = infer_deadline_from_text(text)
    reward = infer_reward_from_text(text)

def is_condition_only_item(item: dict, source_text: str):
    """
    '필수 참여 조건' 아래의 공지방/채팅방 입장 같은 항목이
    독립 숙제로 저장되는 것을 막는다.
    프로젝트명 하드코딩 없이 조건 섹션 기반으로 판단한다.
    """
    title = str(item.get("title", ""))
    summary = str(item.get("summary", ""))
    event_type = str(item.get("event_type", ""))
    deadline = str(item.get("deadline", ""))
    display_time = str(item.get("display_time", ""))
    reward = str(item.get("reward", ""))

    combined_item = f"{title} {summary} {event_type}".lower()

    # 입장/팔로우/가입 계열이 아니면 조건성 항목으로 보지 않는다.
    condition_action = any(
        keyword in combined_item
        for keyword in [
            "입장", "join", "가입", "팔로우", "follow",
            "알림", "공지방", "채팅방", "telegram", "텔레그램",
            "discord", "디스코드"
        ]
    )

    if not condition_action:
        return False

    # 자체 마감/시간이 있으면 독립 숙제일 가능성이 있으므로 제거하지 않는다.
    if deadline or display_time:
        return False

    # 자체 보상이 명확하면 독립 이벤트일 수 있으므로 제거하지 않는다.
    if reward and reward not in ["확인 필요", "없음", ""]:
        return False

    condition_section_patterns = [
        r"필수\s*참여\s*조건",
        r"참여\s*조건",
        r"참여\s*요건",
        r"필수\s*조건",
        r"requirements?",
        r"eligibility",
        r"required",
    ]

    has_condition_section = any(
        re.search(pattern, source_text, re.IGNORECASE)
        for pattern in condition_section_patterns
    )

    if not has_condition_section:
        return False

    # 원문 전체 제목 자체가 입장 이벤트면 제거하면 안 된다.
    first_line = clean_forwarded_first_line(source_text).lower()
    if any(keyword in first_line for keyword in ["입장 이벤트", "join event", "가입 이벤트", "팔로우 이벤트"]):
        return False

    return True


def filter_condition_only_items(items: list, source_text: str):
    """
    AI가 참여 조건을 별도 숙제로 쪼갰을 때 제거한다.
    단, 모든 항목이 제거되는 상황은 방지한다.
    """
    filtered = []

    for item in items:
        if is_condition_only_item(item, source_text):
            debug_log("[CONDITION ITEM REMOVED]", item.get("title"))
            continue

        filtered.append(item)

    if filtered:
        return filtered

    return items    

    lower = text.lower()
    if "ama" in lower:
        event_type = "AMA 청취"
        title = f"{project} AMA 청취" if project != "알 수 없음" else first_line
        summary = f"{project} AMA에 참여" if project != "알 수 없음" else "AMA에 참여"
    elif any(k in lower for k in ["트윗", "tweet", "post", "글쓰기", "후기", "리뷰", "인용"]):
        event_type = "글쓰기"
        title = f"{project} 글쓰기" if project != "알 수 없음" else first_line
        summary = "공지에 안내된 글쓰기/후기 미션을 수행하고 제출"
    elif any(k in lower for k in ["가입", "회원가입", "구글폼", "폼 작성", "폼 제출", "바우처", "쿠폰"]):
        event_type = "기타"
        title = f"{project} 이벤트" if project != "알 수 없음" else first_line
        summary = "공지에 안내된 참여 방법에 따라 신청/폼 제출"
    elif any(k in lower for k in ["입장", "join", "팔로우", "follow"]):
        event_type = "입장"
        title = f"{project} 입장 이벤트" if project != "알 수 없음" else first_line
        summary = "공지에 안내된 커뮤니티 입장/팔로우 미션 수행"
    else:
        event_type = "기타"
        title = first_line
        summary = "공지에 안내된 참여 방법에 따라 미션 수행"

    return {
        "is_homework": True,
        "project": project,
        "title": title[:60],
        "deadline": deadline,
        "display_time": display_time,
        "deadline_type": deadline_type,
        "reward": reward,
        "summary": summary,
        "source_type": "텔레그램",
        "event_type": event_type,
        "reason": "fallback: " + ", ".join(reasons) if reasons else "fallback: 숙제형 공지로 판단됨",
    }


def extract_urls(text: str):
    """
    입력된 원문에서 URL을 추출한다.
    """
    url_pattern = r"https?://[^\s<>\"]+"
    urls = re.findall(url_pattern, text)
    return [url.rstrip(".,)") for url in urls]


def pick_core_links(urls):
    """
    중복 판단에 쓸 핵심 링크만 고른다.
    일반 홈페이지 링크보다 제출폼/미션/X/디스코드 링크를 우선한다.
    """
    priority_keywords = [
        "forms.gle",
        "docs.google.com/forms",
        "x.com",
        "twitter.com",
        "discord.com",
        "galxe.com",
        "zealy.io",
        "questn.com",
        "tally.so",
    ]

    core_links = []

    for url in urls:
        lower_url = url.lower()

        if any(keyword in lower_url for keyword in priority_keywords):
            core_links.append(url)

    return core_links


def find_duplicate_homework(chat_id: int, core_links):
    """
    현재 방 안에서 같은 핵심 링크를 가진 진행중 숙제가 있는지 찾는다.
    """
    if not core_links:
        return None

    homeworks = load_homeworks()
    current_links = set(core_links)

    for hw in homeworks:
        if hw.get("chat_id") != chat_id:
            continue

        if hw.get("status") != "진행중":
            continue

        saved_links = set(hw.get("core_links", []))

        if current_links.intersection(saved_links):
            return hw

    return None


def format_deadline(deadline: str):
    """
    YYYY-MM-DD HH:MM 형식이면 보기 좋게 바꿈.
    자연어 형식이면 그대로 사용.
    저장 직후 안내 메시지용 보조 함수다.
    """
    try:
        dt = datetime.strptime(deadline, "%Y-%m-%d %H:%M")

        if dt.hour == 23 and dt.minute == 59:
            return dt.strftime("~%m/%d")

        if dt.hour == 0 and dt.minute == 0:
            return dt.strftime("~%m/%d")

        return dt.strftime("~%m/%d %H:%M")
    except ValueError:
        return deadline


def parse_deadline_datetime(deadline: str):
    """
    deadline을 datetime으로 변환한다.
    YYYY-MM-DD HH:MM 형식을 우선하고,
    예전 수동 입력인 '5월 10일까지' 같은 형식도 최대한 처리한다.
    """
    if not deadline:
        return None

    try:
        return datetime.strptime(deadline, "%Y-%m-%d %H:%M")
    except ValueError:
        pass

    # 예: 5월 10일까지, 5월10일까지
    match = re.search(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일", deadline)
    if match:
        year = datetime.now().year
        month = int(match.group(1))
        day = int(match.group(2))
        return datetime(year, month, day, 23, 59)

    # 예: 5/10
    match = re.search(r"(\d{1,2})/(\d{1,2})", deadline)
    if match:
        year = datetime.now().year
        month = int(match.group(1))
        day = int(match.group(2))
        return datetime(year, month, day, 23, 59)

    return None


def get_effective_deadline_dt(hw: dict):
    """
    목록/오늘숙제/마감임박 판정에 실제로 사용할 마감 시간.

    deadline_type이 deadline인데 시간이 00:00이면,
    사용자가 체감하는 마감일은 전날이므로 1분 빼서 전날 23:59로 본다.

    단, event_time은 실제 진행 시간이므로 00:00이어도 보정하지 않는다.
    """
    dt = parse_deadline_datetime(hw.get("deadline", ""))

    if not dt:
        dt = parse_deadline_datetime(hw.get("display_time", ""))

    if not dt:
        return None

    deadline_type = hw.get("deadline_type", "unknown")

    if deadline_type != "event_time" and dt.hour == 0 and dt.minute == 0:
        return dt - timedelta(minutes=1)

    return dt


def is_homework_passed(hw: dict):
    dt = get_effective_deadline_dt(hw)

    if not dt:
        return False

    return dt < datetime.now()


def homework_sort_key(hw: dict):
    dt = get_effective_deadline_dt(hw)

    if not dt:
        return datetime.max

    return dt


def format_time_text(dt: datetime):
    hour = dt.hour
    minute = dt.minute

    if hour == 0:
        time_text = "오전 12시"
    elif hour < 12:
        time_text = f"오전 {hour}시"
    elif hour == 12:
        time_text = "오후 12시"
    else:
        time_text = f"오후 {hour - 12}시"

    if minute != 0:
        time_text += f" {minute}분"

    return time_text


def format_display_time_for_list(hw: dict):
    dt = get_effective_deadline_dt(hw)

    if not dt:
        return hw.get("display_time", "") or hw.get("deadline", "")

    deadline_type = hw.get("deadline_type", "unknown")
    date_text = f"{dt.month}/{dt.day}"

    # 참석형 이벤트는 시간까지 보여줌
    if deadline_type == "event_time":
        return f"{date_text} {format_time_text(dt)}"

    # 마감형 숙제는 23:59면 날짜만 보여줌
    if dt.hour == 23 and dt.minute == 59:
        return date_text

    # 마감 시간이 애매하면 시간까지 보여줌
    return f"{date_text} {format_time_text(dt)}"


def analyze_homework_text_sync(text: str):
    """
    AI API로 숙제 공지를 분석한다.
    아직 저장하지 않고, 분석 결과만 확인하는 테스트용 함수.
    """
    if not openai_client:
        raise RuntimeError("OPENAI_API_KEY가 .env 파일에 없습니다.")

    today_text = datetime.now().strftime("%Y-%m-%d")

    prompt = f"""
너는 텔레그램 숙제봇의 숙제 정보 추출기다.

중요:
이 원문은 사용자가 숙제 입력 전용 주제에 직접 넣거나 포워딩한 글이다.
따라서 기본적으로 저장 대상 숙제라고 가정한다.
너의 역할은 "숙제인지 아닌지 심사"하는 것이 아니라,
저장 가능한 숙제 정보로 최대한 변환하는 것이다.

is_homework=false는 매우 예외적으로만 사용한다.
참여 방법, 보상, 일정, 마감, 제출, 폼, 링크, AMA, 이벤트, 챌린지 중 하나라도 있고
사용자가 해야 할 행동이 조금이라도 있으면 is_homework=true로 둔다.

마감일이나 보상이 일부 불명확해도 false로 두지 마라.
모르는 값은 deadline="" 또는 reward="확인 필요"로 둔다.

아래 원문을 읽고 숙제 정보를 JSON으로만 출력해라.
설명 문장, 코드블록, 마크다운 없이 JSON 객체만 출력해라.
출력은 반드시 파싱 가능한 JSON 객체 하나여야 한다.
JSON 문자열 안에는 실제 줄바꿈 문자를 넣지 말고 필요한 경우 공백으로 처리해라.

오늘 날짜는 {today_text} 기준이다.
시간대가 명확하지 않으면 KST로 간주한다.
UTC, EST, EDT, PST, PDT 같은 시간대가 있으면 KST 기준으로 변환한다.

실전 숙제 인식 규칙:
- 원문에 "참여 방법", "이벤트 참여 방법", "챌린지", "미션", "상금", "상품", "보상", "리워드", "추첨", "구글폼", "폼 작성", "폼 제출", "트윗 URL 제출", "댓글로 제출", "링크 제출", "사전등록", "AMA 일정", "라이브", "스테이지", "퀴즈", "포커", "입장", "가입", "팔로우", "인용 리트윗", "리트윗", "알림설정", "후기 남기기" 같은 표현이 있으면 숙제일 가능성이 높다.
- 마감일이라는 단어가 없어도, 기간/집계/추첨/일정/참여 조건/제출 조건이 있으면 숙제로 판단한다.
- "5/11~5/15", "5월 3주차", "매주 일요일 자정", "AMA 일정 : 5/13 20:00 KST" 같은 표현은 deadline 또는 event_time으로 해석한다.
- "회원가입 후 구글폼 작성", "트윗 작성 후 URL 댓글 제출", "사전등록 후 AMA 참여", "팔로우 후 인용 리트윗", "후기 작성 후 링크 제출"처럼 사용자가 해야 할 행동이 있으면 is_homework를 true로 둔다.
- 단순 정보 공유가 아니라 사용자가 참여해서 보상/상금/추첨/포인트/상품/역할/바우처/쿠폰을 받을 수 있으면 숙제로 저장한다.
- "상금 대상 제외", "유효 제출 조건", "조회수 조건", "스팸 제외", "참여자 전원 차등 지급" 같은 조건 문구는 숙제 여부를 부정하는 것이 아니라 참여 조건으로 해석한다.
- 원문이 홍보글처럼 보여도 사용자가 해야 할 행동과 보상이 있으면 숙제다.
- 단순 뉴스/시황/일반 소개글이고 사용자가 해야 할 행동이나 보상이 없으면 is_homework를 false로 둔다.

제목 규칙:
- title에는 원문 문장을 그대로 넣지 말고, 반드시 짧은 숙제 제목만 넣는다.
- Project: Donut Weekly Writing Challenge처럼 프로젝트명이 명시되어 있으면 프로젝트명은 Donut처럼 핵심 이름만 사용한다.
- "Write a short X post...", "Create a post...", "Submit your link..." 같은 작업 문장을 title에 넣지 않는다.
- AMA 관련이면 "프로젝트명 AMA", AMA 리캡이면 "프로젝트명 AMA 리캡"으로 작성한다.
- 입장 이벤트면 "프로젝트명 입장 이벤트", 초대 이벤트면 "프로젝트명 초대 이벤트"로 작성한다.
- 글쓰기 제출이면 "프로젝트명 글쓰기", 후기/사용기 트윗 작성이면 "프로젝트명 후기 글쓰기"로 작성한다.
- 퀴즈면 "프로젝트명 퀴즈", 포커면 "프로젝트명 포커"로 작성한다.
- 바우처/쿠폰 추첨 이벤트면 "프로젝트명 바우처 이벤트" 또는 "프로젝트명 이벤트"로 작성한다.
- 특정 행동형 참여 이벤트면 실제 행동을 반영해 "프로젝트명 토큰 스테이킹", "프로젝트명 대화하기", "프로젝트명 봇만들기", "프로젝트명 후기 작성", "프로젝트명 폼 제출"처럼 작성한다.
- 프로젝트명이 여러 개 언급되면 실제 숙제 행동의 중심 프로젝트를 project로 둔다.
- 예를 들어 ZetaChain 커뮤니티의 Echo 챌린지지만 미션이 Anuma 후기 작성이면 project는 "Anuma", title은 "Anuma 후기 글쓰기"로 둔다.
- PropW x DK 바우처 이벤트면 project는 "PropW", title은 "PropW 바우처 이벤트"로 둔다.
- CreditCoin AMA 이벤트면 project는 "CreditCoin", title은 "CreditCoin AMA 청취"로 둔다.

AMA 분리 규칙:
- 원문 하나 안에 AMA 사전질문 제출 마감과 AMA 라이브/청취 일정이 모두 있으면 숙제 2개로 분리한다.
- 사전질문 제출/질문 작성/질문 폼 제출은 title을 "프로젝트명 AMA 사전질문"으로 둔다. deadline_type은 "deadline"으로 둔다.
- 라이브 AMA 참석/청취/스테이지 참여는 title을 "프로젝트명 AMA 청취"로 둔다. deadline_type은 "event_time"으로 둔다.
- 두 항목의 마감/진행 시간이 다르면 각각 다른 deadline을 가진 별도 item으로 출력한다.
- AMA 리캡 제출이 따로 있으면 "프로젝트명 AMA 리캡"으로 별도 item으로 출력한다.
- AMA 중간에 구글폼이 열린다고 되어 있고 별도 사전질문/사전제출 마감이 없으면 AMA 청취 숙제 하나로 저장한다.
- 사전등록 링크가 있고 별도 사전등록 마감이 없으면 AMA 청취 숙제 하나로 저장하고 summary에 "사전등록 후 AMA에 참여"라고 쓴다.

여러 이벤트 분리 규칙:
- 원문 하나 안에 서로 다른 프로젝트/이벤트가 2개 이상 들어 있으면 반드시 items 배열로 분리한다.
- 예를 들어 "PropW x DK 바우처 이벤트"와 "CreditCoin AMA 이벤트"가 한 원문에 같이 있으면 각각 별도 숙제로 저장한다.
- 제목/프로젝트/마감/보상/요약은 각 이벤트별로 따로 추출한다.
- 중간에 "☑️", "🔥", "📱", "✅", "1️⃣", 프로젝트명, 이벤트명, "AMA 이벤트", "챌린지", "참여하기" 같은 새 제목이 나오면 새 숙제 후보로 본다.
- 서로 다른 링크/보상/기간/참여 방법이 각각 붙어 있으면 별도 숙제로 분리한다.
- 단, 하나의 이벤트 안에 여러 미션 선택지가 있는 경우에는 숙제 하나로 저장하고 summary에 핵심 행동만 요약한다.
참여 조건 처리 규칙:
- "필수 참여 조건", "참여 조건", "조건", "Requirements", "Eligibility" 아래에 있는 항목은 별도 숙제로 분리하지 않는다.
- 예: "공지방 입장", "채팅방 입장", "팔로우", "알림 설정", "역할 받기"가 참여 조건 섹션에 있으면 독립 숙제가 아니라 상위 이벤트의 summary에 포함한다.
- 참여 조건은 "참여 조건으로 공지방/채팅방 입장 필요"처럼 summary에 짧게 합친다.
- 단, 원문 전체가 입장 이벤트 자체인 경우에는 "프로젝트명 입장 이벤트"로 저장한다.
- 즉, "필수 참여 조건" 안의 입장/팔로우는 하위 조건이고, "입장 이벤트", "Join Event", "Follow Event"처럼 이벤트 제목 자체가 입장/팔로우 중심이면 별도 숙제다.
- 날짜별 라인업, 주차별 라인업, 캠페인 일정표는 여러 이벤트 후보일 수 있지만, 본문에서 "이번 주", "1번 주자", "오늘/내일/10일 뒤", "시작됩니다"처럼 현재 참여 대상이 명확히 설명된 항목을 우선 저장한다.
- 라인업 표에 있는 모든 주차를 무조건 개별 숙제로 저장하지 말고, 현재 공지의 실제 참여 대상만 저장한다.

시간 표기 규칙:
- 글쓰기/폼 제출/퀴즈 제출/초대/입장/거래 인증/회원가입/팔로우/인용 리트윗/후기 작성 같은 마감형은 deadline_type을 "deadline"으로 둔다.
- AMA/포커/라이브/게임/스테이지처럼 특정 시간에 진행되는 참석형은 deadline_type을 "event_time"으로 둔다.
- 명확한 날짜와 시간이 있으면 deadline은 반드시 "YYYY-MM-DD HH:MM" 형식으로 출력한다.
- 날짜는 있는데 시간이 없으면 마감형은 23:59로 둔다.
- 날짜는 있는데 시간이 없고 참석형인지 마감형인지 애매하면 deadline_type은 "deadline"으로 두고 23:59로 둔다.
- 날짜를 전혀 알 수 없으면 deadline은 빈 문자열로 둔다. 단, 기간/요일/상대 날짜로 추론 가능하면 추론한다.
- display_time은 사람이 보기 좋게 "5/15", "5/13 오후 8시"처럼 쓴다.

기간/상대 날짜 해석 규칙:
- "5/11~5/15"처럼 기간이 있으면 마지막 날짜를 마감일로 본다. 시간 정보가 없으면 23:59로 둔다.
- "5/11~5/15일 내로 추첨"처럼 종료일이 명시되면 deadline은 "2026-05-15 23:59"로 둔다.
- "5월 3주차", "이번 주", "이번 주차"처럼 주차 표현이 있고 "매주 일요일 자정에 집계 마감"이 있으면 해당 주의 일요일 23:59 마감으로 해석한다.
- 오늘 날짜가 2026-05-11이고 "5월 3주차"라고 되어 있으며 "매주 일요일 자정"이면 deadline은 "2026-05-17 23:59"로 둔다.
- "매주 일요일 자정에 집계가 마감"은 일반적인 챌린지 문맥에서는 해당 주 일요일 하루 끝 23:59로 해석한다.
- "자정"이 마감형에서 특정 날짜와 직접 붙어 있으면 자정 마감 보정 규칙을 따른다.
- "AMA 일정 : 5/13 20:00 KST"는 deadline_type을 "event_time"으로 두고 deadline은 "2026-05-13 20:00"으로 둔다.
- "결과 발표는 월요일"은 마감일이 아니라 발표일이다. deadline으로 사용하지 않는다.
- "추첨하겠습니다", "발표됩니다"는 마감 자체가 아니지만, 기간 종료일이 있으면 그 종료일을 deadline으로 사용한다.

자정 마감 보정 규칙:
- 마감형 숙제에서 "오전 12시", "00:00", "자정", "midnight"가 특정 날짜와 직접 연결되어 나오면 해당 날짜가 시작되자마자 마감되는 것으로 본다.
- 이 경우 사용자가 이해하기 쉽게 deadline을 전날 23:59로 자동 보정한다.
- 예: "5월 12일 오전 12시까지"는 실제로 5월 12일 00:00 마감이므로 deadline은 "2026-05-11 23:59"로 출력한다.
- 예: "May 12 00:00 KST"는 deadline을 "2026-05-11 23:59"로 출력한다.
- 예: "5월 8일 자정까지"가 문맥상 5월 8일 00:00을 뜻하면 deadline은 "2026-05-07 23:59"로 출력한다.
- 단, 원문이 "5월 12일 23:59", "밤 11:59", "end of day"처럼 하루 끝을 뜻하면 그대로 해당 날짜 23:59로 둔다.
- 단, "매주 일요일 자정에 집계 마감"처럼 주간 챌린지의 집계 마감 표현은 실무상 일요일 하루 끝 마감으로 쓰이는 경우가 많으므로 해당 일요일 23:59로 둔다.
- 단, 참석형 이벤트(event_time)에서 00:00에 진행되는 이벤트라면 전날 23:59로 보정하지 말고 해당 날짜 00:00 그대로 둔다.

보상 규칙:
- 보상은 reward 필드에 사람이 보기 좋은 한 줄로 요약한다.
- 보상 항목이 4개 이하이면 중요한 순서대로 모두 표시한다.
- 보상 항목이 5개 이상이면 중요한 보상 4개 정도만 표시하고 마지막에 "등"을 붙인다.
- 중요도는 토큰/에어드랍/USD/상금/WL/NFT/역할/코드/바우처/쿠폰/고가 현물 > 상품권/기프티콘/치킨/커피 > XP/포인트/ENERGY 순서로 판단한다.
- 숫자가 있는 보상은 숫자를 유지한다.
- "상금 풀: 매주 260 USD"는 reward에 "매주 260 USD 상금풀"처럼 유지한다.
- "30$, 70$ 상당 바우처 각각 1개, 1+1 쿠폰 10개"는 reward에 "30달러/70달러 바우처, 1+1 쿠폰"처럼 요약한다.
- "치킨 10마리, 배민 1만원권 5명, 커피 50잔"은 reward에 그대로 요약한다.
- 참여자 전원 차등 지급이면 "참여자 전원 차등 지급"을 reward에 포함한다.
- 보상이 명시되어 있지 않으면 "확인 필요"라고 둔다.

요약 규칙:
- summary는 사용자가 실제로 해야 할 일을 한 문장으로 짧게 쓴다.
- 예: "X에 프로젝트 소개 글을 작성한 뒤 폼에 링크 제출"
- 예: "디스코드 퀴즈 세션에 참여해 정답 제출"
- 예: "텔레그램방에 입장한 뒤 인증 폼 제출"
- 예: "Anuma 관련 트윗을 작성하고 URL을 공지 댓글에 제출"
- 예: "PropW 회원가입 후 구글폼 작성"
- 예: "사전등록 후 CreditCoin AMA에 참여"
- 여러 선택 미션이 있으면 "미션 중 하나를 수행한 뒤 제출"처럼 요약한다.
- 팔로우/알림설정/인용 리트윗/후기 작성이 모두 있으면 핵심 행동을 과도하게 길게 쓰지 말고 한 문장으로 압축한다.

source_type 규칙:
- 원문이 텔레그램 메시지/텔레그램 포워딩이면 source_type은 "텔레그램"으로 둔다.
- 원문에 Discord, 디스코드, Discord channel, 디코 제출 등이 명확히 나오면 source_type은 "디스코드"로 둔다.
- 알 수 없지만 텔레그램 봇에 입력된 공지라면 기본값은 "텔레그램"으로 둔다.

event_type 규칙:
- X/Twitter 글 작성, 후기 작성, 인용 리트윗, 콘텐츠 작성은 "글쓰기"로 둔다.
- AMA 참석/라이브 청취는 "AMA 청취"로 둔다.
- AMA 사전질문은 "AMA 사전질문"으로 둔다.
- AMA 리캡은 "AMA 리캡"으로 둔다.
- 회원가입/폼 작성/바우처 추첨/일반 이벤트는 명확한 분류가 없으면 "기타"로 둔다.
- 텔레그램/디스코드 입장, 팔로우, 커뮤니티 가입이 핵심이면 "입장"으로 둔다.
- 초대가 핵심이면 "초대"로 둔다.
- 퀴즈는 "퀴즈"로 둔다.
- 포커는 "포커"로 둔다.

출력 JSON 형식:
단일 숙제만 있으면 아래처럼 기존 단일 JSON 객체로 출력해도 된다.
{{
  "is_homework": true 또는 false,
  "project": "프로젝트명 또는 알 수 없음",
  "title": "숙제 제목",
  "deadline": "YYYY-MM-DD HH:MM 형식, 모르면 빈 문자열",
  "display_time": "목록에 보여줄 사람 친화적 시간 표현",
  "deadline_type": "deadline 또는 event_time 또는 unknown",
  "reward": "보상 요약",
  "summary": "사용자가 해야 할 일을 한 문장으로 짧게 요약",
  "source_type": "텔레그램 또는 디스코드 또는 알 수 없음",
  "event_type": "글쓰기/AMA/AMA 사전질문/AMA 청취/AMA 리캡/초대/입장/퀴즈/포커/기타",
  "reason": "아주 짧은 판단 근거"
}}

원문 하나에 여러 숙제가 있으면 반드시 아래처럼 items 배열로 출력해라.
{{
  "is_homework": true,
  "items": [
    {{
      "project": "프로젝트명",
      "title": "프로젝트명 AMA 사전질문",
      "deadline": "YYYY-MM-DD HH:MM",
      "display_time": "5/11",
      "deadline_type": "deadline",
      "reward": "보상 요약",
      "summary": "AMA 사전질문을 작성해 제출",
      "source_type": "텔레그램 또는 디스코드 또는 알 수 없음",
      "event_type": "AMA 사전질문",
      "reason": "사전질문 제출 마감이 따로 명시됨"
    }},
    {{
      "project": "프로젝트명",
      "title": "프로젝트명 AMA 청취",
      "deadline": "YYYY-MM-DD HH:MM",
      "display_time": "5/12 오후 9시",
      "deadline_type": "event_time",
      "reward": "보상 요약",
      "summary": "라이브 AMA에 참여",
      "source_type": "텔레그램 또는 디스코드 또는 알 수 없음",
      "event_type": "AMA 청취",
      "reason": "라이브 AMA 시간이 따로 명시됨"
    }}
  ]
}}

분석 예시 1:
원문에 "5월 3주차 Echo 챌린지", "트윗 URL을 댓글로 제출", "상금 풀 매주 260 USD", "매주 일요일 자정 집계 마감"이 있으면 숙제다.
출력 예:
{{
  "is_homework": true,
  "project": "Anuma",
  "title": "Anuma 후기 글쓰기",
  "deadline": "2026-05-17 23:59",
  "display_time": "5/17",
  "deadline_type": "deadline",
  "reward": "매주 260 USD 상금풀, 참여자 전원 차등 지급",
  "summary": "Anuma 관련 트윗을 작성하고 URL을 공지 댓글에 제출",
  "source_type": "텔레그램",
  "event_type": "글쓰기",
  "reason": "트윗 작성과 URL 제출, 주간 집계 마감이 명시됨"
}}

분석 예시 2:
원문에 "PropW x DK 바우처 이벤트", "회원가입", "구글폼 작성", "5/11~5/15일 내로 추첨"이 있으면 숙제다.
출력 예:
{{
  "is_homework": true,
  "project": "PropW",
  "title": "PropW 바우처 이벤트",
  "deadline": "2026-05-15 23:59",
  "display_time": "5/15",
  "deadline_type": "deadline",
  "reward": "30달러/70달러 바우처, 1+1 쿠폰",
  "summary": "PropW 회원가입 후 구글폼 작성",
  "source_type": "텔레그램",
  "event_type": "기타",
  "reason": "회원가입과 구글폼 작성, 이벤트 기간이 명시됨"
}}

분석 예시 3:
원문에 "CreditCoin AMA 이벤트", "AMA 일정 : 5/13 20:00 KST", "상품 : 치킨, 배민, 커피", "사전등록 링크"가 있으면 숙제다.
출력 예:
{{
  "is_homework": true,
  "project": "CreditCoin",
  "title": "CreditCoin AMA 청취",
  "deadline": "2026-05-13 20:00",
  "display_time": "5/13 오후 8시",
  "deadline_type": "event_time",
  "reward": "치킨 10마리, 배민 1만원권 5명, 커피 50잔",
  "summary": "사전등록 후 CreditCoin AMA에 참여",
  "source_type": "텔레그램",
  "event_type": "AMA 청취",
  "reason": "AMA 일정과 사전등록 링크, 상품이 명시됨"
}}

items 배열을 쓸 때도 설명 문장 없이 JSON 객체만 출력해라.

원문:
{text}
""".strip()

    response = openai_client.responses.create(
        model=OPENAI_MODEL,
        input=prompt,
    )

    return response.output_text.strip()


async def analyze_homework_text(text: str):
    return await asyncio.to_thread(analyze_homework_text_sync, text)


def parse_ai_json_result(result_text: str):
    """
    AI가 반환한 JSON 문자열을 dict로 바꾼다.
    혹시 코드블록이 섞여도 최대한 정리해서 파싱한다.
    """
    cleaned = result_text.strip()

    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.startswith("json"):
            cleaned = cleaned[4:].strip()

    start = cleaned.find("{")
    end = cleaned.rfind("}")

    if start == -1 or end == -1:
        raise ValueError("AI 응답에서 JSON 객체를 찾지 못했습니다.")

    json_text = cleaned[start:end + 1]
    return json.loads(json_text)



def normalize_ai_homework_items(ai_data: dict):
    """
    AI 분석 결과가 단일 숙제 JSON이든 items 배열이든
    저장 로직에서 같은 방식으로 다룰 수 있게 list[dict]로 정규화한다.
    """
    if not isinstance(ai_data, dict):
        return []

    if ai_data.get("is_homework") is False:
        return []

    parent_defaults = {
        "project": ai_data.get("project"),
        "source_type": ai_data.get("source_type"),
        "reward": ai_data.get("reward"),
    }

    raw_items = ai_data.get("items")

    if isinstance(raw_items, list):
        items = []

        for item in raw_items:
            if not isinstance(item, dict):
                continue

            if item.get("is_homework") is False:
                continue

            merged = parent_defaults.copy()
            merged.update(item)
            merged["is_homework"] = True
            items.append(merged)

        return items

    return [ai_data]


async def handle_ai_analysis_test(update: Update, context: ContextTypes.DEFAULT_TYPE, source_text: str):
    if not source_text:
        await update.message.reply_text(
            "쭈인님 분석할 공지가 비어있어요오~\n\n"
            "공지 원문도 같이 보내주세요냥!☆\n\n"
            "예시:\n"
            "AI분석\n"
            "여기에 공지 원문 붙여넣기☆"
        )
        return

    try:
        result = await analyze_homework_text(source_text)
    except Exception as e:
        await update.message.reply_text(f"AI 분석 중 오류가 발생했다냥!!.\n\n{e}")
        return

    await update.message.reply_text(
        result[:3500],
        disable_web_page_preview=True,
    )


async def handle_ai_save(update: Update, context: ContextTypes.DEFAULT_TYPE, source_text: str, silent: bool = False):
    """
    AI 분석 결과를 사용자에게 JSON으로 보여주지 않고 바로 숙제로 저장한다.
    원문 하나에서 여러 숙제가 분석되면 각각 별도 숙제로 저장한다.

    운영 원칙:
    - A 입력 주제에 들어온 글은 기본적으로 숙제 후보로 본다.
    - AI가 is_homework=false를 주거나 JSON 파싱에 실패해도,
      원문 구조가 숙제형이면 강제 재분석 또는 범용 fallback으로 저장한다.
    - 프로젝트명을 코드에 하드코딩하지 않는다.
    """
    if not source_text:
        if not silent:
            await update.message.reply_text(
                "저장할 내용을 같이 보내주세요.\n\n"
                "예시:\n"
                "AI저장\n"
                "여기에 공지 원문 붙여넣기"
            )
        return

    urls = extract_urls(source_text)
    core_links = pick_core_links(urls)

    duplicate = find_duplicate_homework(update.effective_chat.id, core_links)

    if duplicate:
        if not silent:
            await update.message.reply_text(
                "이미 같은 링크로 저장된 숙제가 있습니다.\n\n"
                f"{duplicate['title']}"
            )
        return

    likely_homework, homework_reasons = looks_like_homework_text(source_text)
    ai_data = None
    items = []

    try:
        result_text = await analyze_homework_text(source_text)
        debug_log("[AI RESULT]")
        debug_log(result_text)
        ai_data = parse_ai_json_result(result_text)
        items = normalize_ai_homework_items(ai_data)
    except Exception as e:
        debug_log(f"[AI save failed] {e}")

    if not items and likely_homework:
        debug_log("[AI RETURNED NO ITEMS BUT TEXT LOOKS LIKE HOMEWORK]")
        debug_log("reasons:", homework_reasons)

        retry_prompt_text = (
            "중요: 아래 원문은 사용자가 숙제 입력 전용방에 넣은 숙제 공지다. "
            "숙제 여부를 심사하지 말고 정보 추출만 해라. "
            "is_homework는 반드시 true로 두어라. "
            "프로젝트명, 제목, 마감, 보상, 요약을 최대한 추출해라. "
            "모르는 값은 빈 문자열 또는 '확인 필요'로 둔다. "
            "설명 없이 JSON 객체 하나만 출력해라.\n\n"
            f"{source_text}"
        )

        try:
            retry_result_text = await analyze_homework_text(retry_prompt_text)
            debug_log("[AI RETRY RESULT]")
            debug_log(retry_result_text)
            retry_data = parse_ai_json_result(retry_result_text)
            items = normalize_ai_homework_items(retry_data)
        except Exception as e:
            debug_log(f"[AI retry failed] {e}")
            items = []

    if not items and likely_homework:
        generic_item = build_generic_homework_item(source_text, homework_reasons)
        debug_log("[GENERIC FALLBACK USED]")
        debug_log(json.dumps(generic_item, ensure_ascii=False, indent=2))
        items = [generic_item]

    items = filter_condition_only_items(items, source_text)    

    if not items:
        if not silent:
            await update.message.reply_text("숙제로 보이지 않아 저장하지 않았습니다.")
        return

    homeworks = load_homeworks()
    message_link = build_message_link(update)
    next_id = max([hw.get("id", 0) for hw in homeworks], default=0) + 1
    saved_homeworks = []

    for index, item_data in enumerate(items):
        title = normalize_homework_title(item_data, source_text)
        deadline = item_data.get("deadline") or ""
        reward = item_data.get("reward") or "확인 필요"
        summary = item_data.get("summary") or item_data.get("reason") or "요약 없음"

        source_type = item_data.get("source_type") or "텔레그램"
        if source_type == "알 수 없음":
            source_type = "텔레그램"

        homework = {
            "id": next_id + index,
            "chat_id": update.effective_chat.id,
            "thread_id": update.message.message_thread_id,
            "message_id": update.message.message_id,
            "message_link": message_link,
            "project": item_data.get("project") or "알 수 없음",
            "title": title,
            "deadline": deadline,
            "display_time": item_data.get("display_time") or format_deadline(deadline),
            "deadline_type": item_data.get("deadline_type") or "unknown",
            "reward": reward,
            "summary": summary,
            "source_type": source_type,
            "event_type": item_data.get("event_type") or "기타",
            "status": "진행중",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "all_links": urls,
            "core_links": core_links,
            "raw_text": source_text,
            "ai_analyzed": True,
            "split_index": index,
            "split_count": len(items),
        }

        homeworks.append(homework)
        saved_homeworks.append(homework)

    save_homeworks(homeworks)

    for homework in saved_homeworks:
        schedule_ama_reminder(context.job_queue, homework)

    if silent:
        await mark_message_saved(update, context)
    else:
        if len(saved_homeworks) == 1:
            homework = saved_homeworks[0]
            await update.message.reply_text(
                f"숙제를 저장했습니다.\n\n"
                f"{homework['title']} ({format_display_time_for_list(homework)})\n"
                f"보상: {homework['reward']}"
            )
        else:
            lines = [f"숙제 {len(saved_homeworks)}개를 저장했습니다.\n"]
            for homework in saved_homeworks:
                lines.append(f"• {homework['title']} ({format_display_time_for_list(homework)})")
            await update.message.reply_text("\n".join(lines))

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("숙제봇이 실행 중입니다.")


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    help_text = (
        "숙제봇 사용법\n\n"
        "[숙제 저장]\n"
        "입력용 주제에 공지 원문을 붙여넣거나 포워딩하면 자동으로 저장됩니다.\n"
        "입력용 주제에서는 봇이 답장하지 않고 조용히 저장합니다.\n"
        "출력용 주제에서만 숙제 목록을 조회합니다.\n\n"
        "테스트용 수동 입력:\n"
        "프로젝트명\n"
        "숙제 제목\n"
        "마감일\n"
        "보상\n\n"
        "예시:\n"
        "Donut\n"
        "Donut 글쓰기\n"
        "2026-05-12 23:59\n"
        "Special NFT, 100 XP\n\n"
        "[조회]\n"
        "숙제 - 진행중인 전체 숙제 보기\n"
        "오늘 숙제 - 오늘 마감 숙제 보기\n"
        "마감 임박 - 내일부터 4일 안에 마감되는 숙제 보기\n"
        "최근 숙제 - 마감 임박 숙제 보기\n"
        "할만한 숙제 - 마감 임박 숙제 보기\n\n"
        "[완료/삭제]\n"
        "저장한 원문 메시지에 답장으로 완료 또는 삭제를 입력하면 됩니다.\n"
        "완료/삭제는 바로 처리되지 않고 확인 버튼이 뜹니다.\n\n"
        "[설정/테스트]\n"
        "방정보 - 현재 chat_id/thread_id 확인\n"
        "AI분석 - 공지를 JSON으로 분석만 해보기\n"
        "AI저장 - 공지를 분석해서 숙제로 저장하기\n"
        "아침테스트 - 오늘 숙제 출력 테스트\n"
        "오후테스트 - 오후 체크 메시지 테스트"
    )

    await update.message.reply_text(help_text)

def format_homework_item(hw: dict, detailed: bool = True):
    title = html.escape(hw.get("title", "제목 없음"))
    reward = html.escape(hw.get("reward", "없음"))
    summary = html.escape(hw.get("summary", ""))
    link = hw.get("message_link")

    display_time = format_display_time_for_list(hw)
    display_title = f"{title} ({html.escape(display_time)})"

    if link:
        safe_link = html.escape(link, quote=True)
        title_line = f'• <a href="{safe_link}">{display_title}</a>'
    else:
        title_line = f"• {display_title}"

    lines = [title_line]

    if detailed and summary:
        lines.append(f"요약: {summary}")

    if detailed:
        lines.append(f"보상: {reward}\n")

    return lines


CATEGORY_ORDER = ["글쓰기", "커뮤니티 입장", "AMA", "디스코드 이벤트", "기타"]


def get_homework_category(hw: dict):
    """
    전체 숙제 출력용 분류를 정한다.
    디스코드 기반 숙제는 글쓰기/제출형이어도 디스코드 이벤트로 우선 분류한다.
    어느 분류에도 명확히 들어가지 않으면 기타로 둔다.
    """
    title = str(hw.get("title", ""))
    event_type = str(hw.get("event_type", ""))
    source_type = str(hw.get("source_type", ""))
    raw_text = str(hw.get("raw_text", ""))

    combined = f"{title} {event_type} {source_type} {raw_text}".lower()

    # 디스코드 기반 숙제는 글쓰기/제출형이어도 디스코드 이벤트로 보낸다.
    if (
        "디스코드" in combined
        or "discord" in combined
        or source_type.lower() == "디스코드"
    ):
        return "디스코드 이벤트"

    if "ama" in combined or "에이엠에이" in combined:
        return "AMA"

    if (
        "글쓰기" in combined
        or "writing" in combined
        or "write" in combined
        or "x post" in combined
        or "post" in combined
    ):
        return "글쓰기"

    if (
        "입장" in combined
        or "초대" in combined
        or "join" in combined
        or "invite" in combined
        or "follow" in combined
        or "커뮤니티" in combined
        or "community" in combined
    ):
        return "커뮤니티 입장"

    return "기타"


def group_homeworks_by_category(homeworks):
    grouped = {category: [] for category in CATEGORY_ORDER}

    for hw in homeworks:
        category = get_homework_category(hw)
        if category not in grouped:
            category = "기타"
        grouped[category].append(hw)

    for category in CATEGORY_ORDER:
        grouped[category].sort(key=homework_sort_key)

    return grouped


async def show_homework(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    homeworks = load_homeworks()

    active_homeworks = [
        hw for hw in homeworks
        if hw.get("chat_id") == chat_id
        and hw.get("status") == "진행중"
        and not is_homework_passed(hw)
    ]

    if not active_homeworks:
        await update.message.reply_text("현재 진행중인 숙제가 없습니다.")
        return

    active_homeworks.sort(key=homework_sort_key)
    grouped = group_homeworks_by_category(active_homeworks)

    lines = ["전체 숙제\n"]

    for category in CATEGORY_ORDER:
        items = grouped.get(category, [])
        if not items:
            continue

        if len(lines) > 1:
            lines.append("")

        lines.append(f"{category}\n")

        for hw in items:
            lines.extend(format_homework_item(hw, detailed=False))

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


def get_active_homeworks_for_chat(chat_id: int):
    homeworks = load_homeworks()

    active_homeworks = [
        hw for hw in homeworks
        if hw.get("chat_id") == chat_id
        and hw.get("status") == "진행중"
        and not is_homework_passed(hw)
    ]

    active_homeworks.sort(key=homework_sort_key)
    return active_homeworks


def get_today_homeworks_for_chat(chat_id: int):
    homeworks = load_homeworks()
    today = datetime.now().date()

    today_homeworks = []

    for hw in homeworks:
        if hw.get("chat_id") != chat_id:
            continue

        if hw.get("status") != "진행중":
            continue

        deadline_dt = get_effective_deadline_dt(hw)

        if not deadline_dt:
            continue

        if deadline_dt.date() == today and not is_homework_passed(hw):
            today_homeworks.append(hw)

    today_homeworks.sort(key=homework_sort_key)
    return today_homeworks


def get_upcoming_homeworks_for_chat(chat_id: int, days: int = 4):
    homeworks = load_homeworks()

    today = datetime.now().date()
    end_date = today + timedelta(days=days)

    upcoming_homeworks = []

    for hw in homeworks:
        if hw.get("chat_id") != chat_id:
            continue

        if hw.get("status") != "진행중":
            continue

        deadline_dt = get_effective_deadline_dt(hw)

        if not deadline_dt:
            continue

        # 이미 지난 숙제 제외
        if is_homework_passed(hw):
            continue

        # 오늘은 오늘숙제에서 따로 보니까 제외
        if deadline_dt.date() <= today:
            continue

        # 내일부터 지정 일수 안에 마감되는 숙제만 포함
        if deadline_dt.date() <= end_date:
            upcoming_homeworks.append(hw)

    upcoming_homeworks.sort(key=homework_sort_key)
    return upcoming_homeworks


async def show_today_homework(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    today_homeworks = get_today_homeworks_for_chat(chat_id)

    if not today_homeworks:
        await update.message.reply_text("오늘 마감인 숙제가 없습니다.")
        return

    lines = ["오늘 마감 숙제\n"]

    for hw in today_homeworks:
        lines.extend(format_homework_item(hw, detailed=True))

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def show_upcoming_homework(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    upcoming_homeworks = get_upcoming_homeworks_for_chat(chat_id, days=4)

    if not upcoming_homeworks:
        await update.message.reply_text("마감 임박 숙제가 없습니다.")
        return

    lines = ["마감 임박 숙제\n"]

    for hw in upcoming_homeworks:
        lines.extend(format_homework_item(hw, detailed=True))

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def show_afternoon_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "숙제 체크 시간입니다.\n\n"
        "오늘 마감 숙제를 확인해 주세요."
    )

def is_ama_event_homework(hw: dict):
    """
    AMA 시작 알림 대상인지 확인한다.
    AMA 사전질문/리캡 같은 deadline형은 제외하고,
    실제 참석형 AMA만 알림 대상으로 본다.
    """
    title = str(hw.get("title", "")).lower()
    event_type = str(hw.get("event_type", "")).lower()
    deadline_type = hw.get("deadline_type", "")

    if deadline_type != "event_time":
        return False

    combined = f"{title} {event_type}"

    if "ama" not in combined and "에이엠에이" not in combined:
        return False

    return True


def build_ama_reminder_text(hw: dict):
    title = hw.get("title", "AMA")
    link = hw.get("message_link")

    # "CreditCoin AMA 청취" -> "CreditCoin AMA"
    display_title = title.replace(" AMA 청취", " AMA").replace(" AMA 참석", " AMA")

    reminder_text = f"{display_title}가 곧 시작됩니다"

    if link:
        safe_link = html.escape(link, quote=True)
        safe_text = html.escape(reminder_text)
        return f'<a href="{safe_link}">{safe_text}</a>'

    return html.escape(reminder_text)


async def send_ama_start_reminder(context: ContextTypes.DEFAULT_TYPE):
    """
    AMA 시작 10분 전 알림.
    예약 당시 데이터만 믿지 않고, homework.json에서 다시 확인한다.
    완료/삭제된 숙제면 알림을 보내지 않는다.
    """
    data = context.job.data or {}
    homework_id = data.get("homework_id")

    if homework_id is None:
        return

    homeworks = load_homeworks()
    target = None

    for hw in homeworks:
        if hw.get("id") == homework_id:
            target = hw
            break

    if not target:
        return

    if target.get("status") != "진행중":
        return

    if not is_ama_event_homework(target):
        return

    if HOMEWORK_CHAT_ID is None or HOMEWORK_OUTPUT_THREAD_ID is None:
        return

    await context.bot.send_message(
        chat_id=HOMEWORK_CHAT_ID,
        message_thread_id=HOMEWORK_OUTPUT_THREAD_ID,
        text=build_ama_reminder_text(target),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


def schedule_ama_reminder(job_queue, hw: dict):
    """
    AMA 시작 10분 전 알림을 예약한다.
    봇이 재시작되면 기존 예약은 사라지므로,
    main_async() 시작 시 기존 숙제들을 다시 예약해야 한다.
    """
    if not job_queue:
        return

    if not is_ama_event_homework(hw):
        return

    dt = get_effective_deadline_dt(hw)

    if not dt:
        return

    remind_at = dt - timedelta(minutes=10)
    now = datetime.now()

    if remind_at <= now:
        return

    homework_id = hw.get("id")

    if homework_id is None:
        return

    job_name = f"ama_reminder_{homework_id}"

    # 중복 예약 방지
    for job in job_queue.get_jobs_by_name(job_name):
        job.schedule_removal()

    seconds = (remind_at - now).total_seconds()

    job_queue.run_once(
        send_ama_start_reminder,
        when=seconds,
        name=job_name,
        data={"homework_id": homework_id},
    )

    debug_log(f"[AMA REMINDER SCHEDULED] id={homework_id} at={remind_at}")


def schedule_existing_ama_reminders(job_queue):
    """
    봇 재시작 시 homework.json에 이미 저장되어 있던 AMA 알림을 다시 예약한다.
    """
    if HOMEWORK_CHAT_ID is None:
        return

    homeworks = load_homeworks()

    for hw in homeworks:
        if hw.get("chat_id") != HOMEWORK_CHAT_ID:
            continue

        if hw.get("status") != "진행중":
            continue

        schedule_ama_reminder(job_queue, hw)

async def send_morning_reminder(context: ContextTypes.DEFAULT_TYPE):
    """
    아침 알림: 오늘 마감 숙제만 출력 주제에 보낸다.
    """
    if HOMEWORK_CHAT_ID is None or HOMEWORK_OUTPUT_THREAD_ID is None:
        return

    today_homeworks = get_today_homeworks_for_chat(HOMEWORK_CHAT_ID)

    if not today_homeworks:
        await context.bot.send_message(
            chat_id=HOMEWORK_CHAT_ID,
            message_thread_id=HOMEWORK_OUTPUT_THREAD_ID,
            text="오늘 마감인 숙제가 없습니다.",
        )
        return

    lines = ["오늘 마감 숙제\n"]

    for hw in today_homeworks:
        lines.extend(format_homework_item(hw, detailed=True))

    await context.bot.send_message(
        chat_id=HOMEWORK_CHAT_ID,
        message_thread_id=HOMEWORK_OUTPUT_THREAD_ID,
        text="\n".join(lines),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def send_afternoon_reminder(context: ContextTypes.DEFAULT_TYPE):
    """
    오후 알림: 목록을 길게 보내지 않고 체크 메시지만 보낸다.
    """
    if HOMEWORK_CHAT_ID is None or HOMEWORK_OUTPUT_THREAD_ID is None:
        return

    await context.bot.send_message(
        chat_id=HOMEWORK_CHAT_ID,
        message_thread_id=HOMEWORK_OUTPUT_THREAD_ID,
        text="숙제 체크 시간입니다.\n\n오늘 마감 숙제를 확인해 주세요.",
    )

def find_homework_by_list_number(chat_id: int, number_text: str):
    try:
        index = int(number_text) - 1
    except ValueError:
        return None

    active_homeworks = get_active_homeworks_for_chat(chat_id)

    if index < 0 or index >= len(active_homeworks):
        return None

    return active_homeworks[index]


def find_homework_by_replied_message(chat_id: int, replied_message_id: int):
    homeworks = load_homeworks()

    for hw in homeworks:
        if hw.get("chat_id") != chat_id:
            continue

        if hw.get("status") != "진행중":
            continue

        if hw.get("message_id") == replied_message_id:
            return hw

    return None

def normalize_title_for_delete_match(value: str):
    value = str(value or "")
    value = html.unescape(value)
    value = re.sub(r"\s+", " ", value).strip()
    return value.lower()


def extract_delete_titles_from_text(text: str):
    """
    예:
    • peaq 한국 공지방 입장 ()
    • peaq 한국 채팅방 입장 ()
    삭제

    위 형식에서 삭제 대상 제목만 추출한다.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]

    if len(lines) < 2:
        return []

    last_line = lines[-1].strip()

    if last_line not in ["삭제", "삭제해줘", "숙제삭제"]:
        return []

    body_lines = lines[:-1]

    section_names = {
        "전체 숙제",
        "글쓰기",
        "커뮤니티 입장",
        "AMA",
        "디스코드 이벤트",
        "기타",
        "오늘 마감 숙제",
        "마감 임박 숙제",
    }

    bullet_titles = []
    normal_titles = []

    for raw_line in body_lines:
        line = raw_line.strip()

        if not line:
            continue

        if line in section_names:
            continue

        is_bullet = line.startswith(("•", "-", "*"))

        # 앞쪽 bullet 제거
        line = re.sub(r"^[•\-\*]\s*", "", line).strip()

        # 뒤쪽 링크 괄호 제거: (https://...)
        line = re.sub(r"\s*\(https?://[^)]*\)\s*$", "", line).strip()

        # 뒤쪽 생 URL 제거
        line = re.sub(r"\s+https?://\S+\s*$", "", line).strip()

        # 뒤쪽 날짜/시간/빈 괄호 제거: (5/17), (5/12 오후 10시), ()
        line = re.sub(r"\s*\([^)]*\)\s*$", "", line).strip()

        if not line:
            continue

        if is_bullet:
            bullet_titles.append(line)
        else:
            normal_titles.append(line)

    # 전체 숙제 목록을 통째로 붙여넣었을 때는 bullet 줄만 삭제 대상으로 본다.
    if bullet_titles:
        return bullet_titles

    return normal_titles


async def ask_confirm_bulk_delete_by_titles(update: Update, context: ContextTypes.DEFAULT_TYPE, titles: list[str]):
    """
    제목 목록으로 진행중 숙제를 찾아 다중 삭제 확인 버튼을 띄운다.
    """
    chat_id = update.effective_chat.id
    homeworks = load_homeworks()

    active_homeworks = [
        hw for hw in homeworks
        if hw.get("chat_id") == chat_id
        and hw.get("status") == "진행중"
    ]

    title_map = {}

    for hw in active_homeworks:
        key = normalize_title_for_delete_match(hw.get("title", ""))
        title_map.setdefault(key, []).append(hw)

    matched_homeworks = []
    missing_titles = []

    for title in titles:
        key = normalize_title_for_delete_match(title)
        matches = title_map.get(key, [])

        if not matches:
            missing_titles.append(title)
            continue

        # 같은 제목이 여러 개 있으면 전부 후보로 넣는다.
        matched_homeworks.extend(matches)

    # id 기준 중복 제거
    unique = {}
    for hw in matched_homeworks:
        unique[hw.get("id")] = hw

    matched_homeworks = list(unique.values())

    if not matched_homeworks:
        await update.message.reply_text(
            "삭제할 진행중 숙제를 찾지 못했습니다.\n\n"
            "제목이 목록에 표시된 것과 같은지 확인해 주세요."
        )
        return

    token = str(int(datetime.now().timestamp() * 1000))

    pending = context.chat_data.setdefault("pending_bulk_deletes", {})
    pending[token] = {
        "chat_id": chat_id,
        "homework_ids": [hw["id"] for hw in matched_homeworks],
    }

    lines = ["삭제 확인\n"]

    for hw in matched_homeworks:
        lines.append(f"• {hw.get('title', '제목 없음')}")

    if missing_titles:
        lines.append("")
        lines.append("찾지 못한 항목")
        for title in missing_titles:
            lines.append(f"• {title}")

    lines.append("")
    lines.append("위 숙제를 삭제 처리할까요?")

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("삭제", callback_data=f"bulk_delete:confirm:{token}"),
            InlineKeyboardButton("취소", callback_data=f"bulk_delete:cancel:{token}"),
        ]
    ])

    await update.message.reply_text(
        "\n".join(lines),
        reply_markup=keyboard,
    )

async def ask_confirm_status_change(update: Update, action: str, number_text: str):
    chat_id = update.effective_chat.id
    homework = find_homework_by_list_number(chat_id, number_text)

    if not homework:
        await update.message.reply_text("해당 번호의 진행중 숙제를 찾을 수 없습니다.")
        return

    if action == "complete":
        label = "완료"
        question = "완료 처리할까요?"
    elif action == "delete":
        label = "삭제"
        question = "삭제 처리할까요?"
    else:
        await update.message.reply_text("알 수 없는 작업입니다.")
        return

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("확인", callback_data=f"{action}:confirm:{homework['id']}"),
            InlineKeyboardButton("취소", callback_data=f"{action}:cancel:{homework['id']}"),
        ]
    ])

    await update.message.reply_text(
        f"{label} 확인\n\n"
        f"{homework['title']}\n"
        f"{question}",
        reply_markup=keyboard,
    )


async def ask_confirm_status_change_by_reply(update: Update, action: str):
    if not update.message or not update.message.reply_to_message:
        return False

    chat_id = update.effective_chat.id
    replied_message_id = update.message.reply_to_message.message_id

    homework = find_homework_by_replied_message(chat_id, replied_message_id)

    if not homework:
        await update.message.reply_text("이 원문 메시지에 연결된 진행중 숙제를 찾을 수 없습니다.")
        return True

    if action == "complete":
        label = "완료"
        question = "완료 처리할까요?"
    elif action == "delete":
        label = "삭제"
        question = "삭제 처리할까요?"
    else:
        await update.message.reply_text("알 수 없는 작업입니다.")
        return True

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("확인", callback_data=f"{action}:confirm:{homework['id']}"),
            InlineKeyboardButton("취소", callback_data=f"{action}:cancel:{homework['id']}"),
        ]
    ])

    await update.message.reply_text(
        f"{label} 확인\n\n"
        f"{homework['title']}\n"
        f"{question}",
        reply_markup=keyboard,
    )

    return True


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = query.data or ""

    if data.startswith("bulk_delete:"):
        parts = data.split(":")

        if len(parts) != 3:
            await query.edit_message_text("잘못된 요청입니다.")
            return

        _, decision, token = parts

        pending = context.chat_data.get("pending_bulk_deletes", {})
        request = pending.pop(token, None)

        if decision == "cancel":
            await query.edit_message_text("취소했습니다.")
            return

        if decision != "confirm":
            await query.edit_message_text("잘못된 요청입니다.")
            return

        if not request:
            await query.edit_message_text("삭제 요청이 만료되었거나 찾을 수 없습니다.")
            return

        request_chat_id = request.get("chat_id")
        homework_ids = set(request.get("homework_ids", []))

        if request_chat_id != query.message.chat_id:
            await query.edit_message_text("이 방의 숙제가 아닙니다.")
            return

        homeworks = load_homeworks()
        deleted_titles = []

        for hw in homeworks:
            if hw.get("chat_id") != query.message.chat_id:
                continue

            if hw.get("id") not in homework_ids:
                continue

            if hw.get("status") != "진행중":
                continue

            hw["status"] = "삭제됨"
            hw["updated_at"] = datetime.now().isoformat(timespec="seconds")
            deleted_titles.append(hw.get("title", "제목 없음"))

        save_homeworks(homeworks)

        if not deleted_titles:
            await query.edit_message_text("삭제할 진행중 숙제를 찾지 못했습니다.")
            return

        lines = ["삭제 처리했습니다.\n"]

        for title in deleted_titles:
            lines.append(f"• {title}")

        await query.edit_message_text("\n".join(lines))
        return

    parts = data.split(":")

    if len(parts) != 3:
        await query.edit_message_text("잘못된 요청입니다.")
        return

    action, decision, homework_id_text = parts

    try:
        homework_id = int(homework_id_text)
    except ValueError:
        await query.edit_message_text("잘못된 숙제 번호입니다.")
        return

    if decision == "cancel":
        await query.edit_message_text("취소했습니다.")
        return

    if decision != "confirm":
        await query.edit_message_text("잘못된 요청입니다.")
        return

    homeworks = load_homeworks()
    target = None

    for hw in homeworks:
        if hw.get("id") == homework_id:
            target = hw
            break

    if not target:
        await query.edit_message_text("숙제를 찾을 수 없습니다.")
        return

    if target.get("chat_id") != query.message.chat_id:
        await query.edit_message_text("이 방의 숙제가 아닙니다.")
        return

    if action == "complete":
        target["status"] = "완료"
        result_text = "완료 처리했습니다."
    elif action == "delete":
        target["status"] = "삭제됨"
        result_text = "삭제 처리했습니다."
    else:
        await query.edit_message_text("알 수 없는 작업입니다.")
        return

    target["updated_at"] = datetime.now().isoformat(timespec="seconds")
    save_homeworks(homeworks)

    await query.edit_message_text(
        f"{result_text}\n\n"
        f"{target['title']}"
    )

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message

    if not message:
        return

    raw_text = message.text or message.caption or ""

    if not raw_text:
        return

    text = raw_text.strip()

    if not text:
        return

    chat = update.effective_chat
    preview = text.replace("\n", " ")[:120]
    debug_log(
        "[INCOMING] "
        f"chat_id={chat.id if chat else None} "
        f"thread_id={message.message_thread_id} "
        f"input={is_homework_input_topic(update)} "
        f"output={is_homework_output_topic(update)} "
        f"has_text={bool(message.text)} "
        f"has_caption={bool(message.caption)} "
        f"preview={preview}"
    )

    if text in ["도움말", "사용법", "명령어"]:
        await help_command(update, context)
        return

    if text in ["방정보", "채팅정보", "id", "ID"]:
        await update.message.reply_text(format_scope_info(update))
        return

    # 완료/삭제는 원문 메시지에 답장하는 방식이므로 입력 주제에서도 먼저 처리한다.
    if text == "완료":
        handled = await ask_confirm_status_change_by_reply(update, "complete")
        if handled:
            return

    if text == "삭제":
        handled = await ask_confirm_status_change_by_reply(update, "delete")
        if handled:
            return

    bulk_delete_titles = extract_delete_titles_from_text(text)

    if bulk_delete_titles:
        await ask_confirm_bulk_delete_by_titles(update, context, bulk_delete_titles)
        return    

    # 입력용 A/B 주제에서만 자동 저장한다.
    # 사용자가 실수로 AI분석/AI저장을 붙여도 A/B 주제에서는 JSON을 출력하지 않는다.
    if is_homework_input_topic(update):
        source_text = re.sub(r"^(AI분석|ai분석|AI저장|ai저장)\s*", "", text).strip()
        await handle_ai_save(update, context, source_text, silent=True)
        return

    # 입력 주제도 출력 주제도 아니면 아무것도 하지 않는다.
    # 일반 잡담/공유 주제에서 줄이 많은 글이 수동 숙제로 오인 저장되는 것을 막는다.
    if not is_homework_output_topic(update):
        return

    if text.startswith("AI저장") or text.startswith("ai저장"):
        source_text = text.replace("AI저장", "", 1).replace("ai저장", "", 1).strip()
        await handle_ai_save(update, context, source_text)
        return

    if text.startswith("AI분석") or text.startswith("ai분석"):
        source_text = text.replace("AI분석", "", 1).replace("ai분석", "", 1).strip()
        await handle_ai_analysis_test(update, context, source_text)
        return

    if text in ["숙제", "숙제 보여줘", "숙제 알려줘"]:
        await show_homework(update, context)
        return

    if text in ["오늘숙제", "오늘 숙제", "오늘 마감", "오늘 마감 숙제"]:
        await show_today_homework(update, context)
        return

    if text in ["마감 임박", "마감임박", "최근 숙제", "최근숙제", "할만한 숙제", "할만한숙제"]:
        await show_upcoming_homework(update, context)
        return

    if text in ["아침테스트", "아침 테스트"]:
        await show_today_homework(update, context)
        return

    if text in ["오후테스트", "오후 테스트"]:
        await show_afternoon_check(update, context)
        return

    # 번호 방식은 백업용으로만 유지
    if text.startswith("완료 "):
        number_text = text.replace("완료 ", "", 1).strip()
        await ask_confirm_status_change(update, "complete", number_text)
        return

    if text.startswith("숙제삭제 "):
        number_text = text.replace("숙제삭제 ", "", 1).strip()
        await ask_confirm_status_change(update, "delete", number_text)
        return

    # 수동 입력 저장은 출력 주제에서만 허용한다.
    parsed = parse_manual_homework(text)

    if parsed:
        urls = extract_urls(text)
        core_links = pick_core_links(urls)

        duplicate = find_duplicate_homework(update.effective_chat.id, core_links)

        if duplicate:
            await update.message.reply_text(
                "이미 같은 링크로 저장된 숙제가 있습니다.\n\n"
                f"{duplicate['title']}"
            )
            return

        homeworks = load_homeworks()
        message_link = build_message_link(update)

        next_id = max([hw.get("id", 0) for hw in homeworks], default=0) + 1

        homework = {
            "id": next_id,
            "chat_id": update.effective_chat.id,
            "thread_id": update.message.message_thread_id,
            "message_id": update.message.message_id,
            "message_link": message_link,
            "project": parsed["project"],
            "title": parsed["title"],
            "deadline": parsed["deadline"],
            "display_time": format_deadline(parsed["deadline"]),
            "deadline_type": "deadline",
            "reward": parsed["reward"],
            "summary": "",
            "source_type": parsed["source_type"],
            "event_type": "기타",
            "status": "진행중",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "all_links": urls,
            "core_links": core_links,
            "ai_analyzed": False,
        }

        homeworks.append(homework)
        save_homeworks(homeworks)

        schedule_ama_reminder(context.job_queue, homework)

        await update.message.reply_text(
            f"숙제를 저장했습니다.\n\n"
            f"{homework['title']} ({format_display_time_for_list(homework)})\n"
            f"보상: {homework['reward']}"
        )
        return

    return


async def main_async():
    if not BOT_TOKEN:
        raise RuntimeError(".env 파일에 TELEGRAM_BOT_TOKEN이 없습니다.")

    ensure_data_file()

    app = Application.builder().token(BOT_TOKEN).build()

    app.job_queue.run_daily(
        send_morning_reminder,
        time=MORNING_REMINDER_TIME.replace(tzinfo=REMINDER_TZ),
        days=(0, 1, 2, 3, 4, 5, 6),
        name="morning_reminder",
        chat_id=HOMEWORK_CHAT_ID,
    )

    app.job_queue.run_daily(
        send_afternoon_reminder,
        time=AFTERNOON_REMINDER_TIME.replace(tzinfo=REMINDER_TZ),
        days=(0, 1, 2, 3, 4, 5, 6),
        name="afternoon_reminder",
        chat_id=HOMEWORK_CHAT_ID,
    )

    schedule_existing_ama_reminders(app.job_queue)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CallbackQueryHandler(handle_callback))
    # TEXT만 받으면 사진/링크프리뷰/포워딩 캡션 메시지를 놓칠 수 있으므로,
    # 모든 일반 메시지를 handle_text에서 직접 text/caption으로 판별한다.
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_text))

    print("숙제봇 실행 중...")

    await app.initialize()
    await app.start()
    await app.updater.start_polling()

    try:
        await asyncio.Event().wait()
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()


def main():
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
