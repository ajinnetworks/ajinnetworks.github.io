"""하루 발행 상한 가드 (KST 날짜 기준).

GitHub Actions 의 `schedule` cron 은 부하에 따라 예정 시각(09:00 KST)보다 몇 시간
늦게 실행된다. 그 사이 수동 `workflow_dispatch` 실행이 이미 오늘 몫을 발행했어도
지연된 schedule 실행이 그대로 한 번 더 발행해 하루 6편이 된 날이 반복됐다
(2026-12-17·19·22·24, 12-26 도 같은 위험).

이 모듈은 KST 오늘 날짜로 저장소 `_posts` 에 이미 발행된 자동 포스트(작성자
`AI Agent`) 수를 세고, 상한(config blog.daily_post_limit, 기본 3편)에 도달했으면
발행을 건너뛰게 한다. 실행 경로(schedule·수동)를 구분하지 않으므로 같은 날 두 번째
실행은 오류 없이(no-op success) 빠져나간다.

상한에 아직 닿지 않았더라도 남은 허용량(`limit - published`)만큼만 배치를 진행한다.
이전 실행이 1~2편만 발행하고 끝났을 때 다음 실행이 다시 3편을 골라
하루 5편까지 나가는 일을 막기 위해서다.
"""

import logging
import os
import re
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ROOT = Path(__file__).parent.parent
KST = ZoneInfo("Asia/Seoul")

DEFAULT_DAILY_LIMIT = 3
AUTO_AUTHOR = "AI Agent"
_DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})-")


def posts_dir() -> Path:
    return Path(os.getenv("BLOG_POSTS_DIR") or (ROOT / "_posts"))


def _author_from_front_matter(raw: str) -> str:
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("author:"):
            return line[7:].strip().strip("'\"")
    return ""


def resolve_daily_limit() -> int:
    """상한: 환경변수 DAILY_PUBLISH_LIMIT > config/settings.yaml blog.daily_post_limit > 기본 3."""
    value = (os.getenv("DAILY_PUBLISH_LIMIT") or "").strip()
    if value:
        return max(1, int(value))
    config_path = ROOT / "config" / "settings.yaml"
    try:
        import yaml  # 의존성이 없으면 기본값 사용 (가드 자체는 계속 동작)
        config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        limit = (config.get("blog") or {}).get("daily_post_limit")
        if limit is not None:
            return max(1, int(limit))
    except Exception as error:  # noqa: BLE001
        logger.warning("[DAILY-GUARD] daily_post_limit 설정을 읽지 못해 기본값 %s 사용: %s",
                       DEFAULT_DAILY_LIMIT, error)
    return DEFAULT_DAILY_LIMIT


def published_auto_posts_on(day: date, directory: str | Path | None = None) -> list[str]:
    """`day` 날짜 파일명(`YYYY-MM-DD-*.md`) 중 작성자가 AI Agent 인 포스트 파일명."""
    target = Path(directory) if directory else posts_dir()
    if not target.is_dir():
        logger.warning("[DAILY-GUARD] 게시글 폴더가 없습니다: %s", target)
        return []
    day_prefix = day.isoformat()
    files = []
    for path in sorted(target.glob("*.md")):
        match = _DATE_PREFIX.match(path.name)
        if not match or match.group(1) != day_prefix:
            continue
        try:
            author = _author_from_front_matter(path.read_text(encoding="utf-8", errors="ignore"))
        except OSError as exc:
            logger.warning("[DAILY-GUARD] 게시글 읽기 건너뜀: %s (%s)", path.name, exc)
            continue
        if author == AUTO_AUTHOR:
            files.append(path.name)
    return files


def kst_today() -> date:
    return datetime.now(KST).date()


def remaining_daily_allowance(daily: dict) -> int:
    """오늘 상한까지 남은 발행 허용량(편). 이미 상한 이상이면 0."""
    return max(0, int(daily["limit"]) - int(daily["published"]))


def limit_batch_to_allowance(items: list, daily: dict | None) -> tuple[list, int]:
    """배치를 오늘 잔여 허용량까지만 앞에서부터 남긴다.

    daily(check_daily_limit 결과)가 없으면(dry-run 등) 그대로 둔다.
    반환: (남긴 목록, 잘라낸 개수)
    """
    items = list(items)
    if not daily:
        return items, 0
    kept = items[:remaining_daily_allowance(daily)]
    return kept, len(items) - len(kept)


def check_daily_limit(
    today: date | None = None,
    limit: int | None = None,
    directory: str | Path | None = None,
) -> dict:
    """오늘 발행 수와 상한 도달 여부. load 실패도 fail-open (0편으로 보고 발행 진행)."""
    today = today or kst_today()
    limit = limit if limit is not None else resolve_daily_limit()
    try:
        files = published_auto_posts_on(today, directory)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[DAILY-GUARD] 오늘 발행분 계산 실패, 가드 생략: %s", exc)
        files = []
    return {
        "date": today.isoformat(),
        "limit": limit,
        "published": len(files),
        "reached": len(files) >= limit,
        "files": files,
    }
