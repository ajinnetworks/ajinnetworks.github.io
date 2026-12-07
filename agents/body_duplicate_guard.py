"""발행 전 본문 근접 중복 검사.

발행 파이프라인은 지금까지 파일 경로(제목 슬러그)만 중복 비교했다. 그래서 주제를
반영하지 않은 템플릿 본문이 그대로 게시되어, 2026-08~10 발행분 2개 묶음 45편이
거의 같은 본문으로 사이트에 남아 있다. 이 모듈은 발행 직전에 후보 본문을
  1) 최근 게시글(_posts)과
  2) 같은 회차에서 이미 통과한 본문과
5-gram Jaccard 유사도로 비교하고, 임계값 이상이면 발행을 보류한다.

측정 기준 (2026-12-07, _posts 359편 = 64,261쌍, 공백 제거 5-gram):
  - 일반 쌍: 중앙값 0.052, 90백분위 0.077
  - 템플릿 중복 묶음: 739쌍 모두 0.700 이상 (최대 1.000)
  - 0.08~0.70 구간은 비어 있어, 임계값 0.5 는 미탐/오탐 여유가 크다.
blog-agent PR #24("Block near-duplicate post bodies before publishing")와 같은
샤글 크기(5)·임계값(0.5)이며, 그쪽 결정적 Safe Mode 템플릿용 골격 제외 로직은
이 저장소 본문이 주제별 Gemini 생성문이라 필요하지 않아 이식하지 않았다.

게시글 이력 로딩은 fail-open 이다. _posts 를 읽지 못해도 같은 회차 글끼리는
계속 비교하고, 발행은 경고만 남기고 진행한다(발행 중단이 더 큰 손실).
"""

import logging
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ROOT = Path(__file__).parent.parent
KST = ZoneInfo("Asia/Seoul")

BODY_SIMILARITY_THRESHOLD = 0.5
HISTORY_DAYS = 180
HISTORY_MAX_POSTS = 400
SHINGLE_SIZE = 5

HistoryLoader = Callable[[int], list[tuple[str, str]]]


def strip_front_matter(text: str) -> str:
    """Jekyll front matter(--- ... ---)를 본문 비교 대상에서 제외한다."""
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    return text[end + 4:] if end > 0 else text


def body_shingles(text: str, size: int = SHINGLE_SIZE) -> set[str]:
    """비교용 5-gram 집합(공백 제거). 같은 본문을 여러 번 비교할 때 재사용한다."""
    compact = "".join(str(text or "").split())
    return {compact[i:i + size] for i in range(len(compact) - size + 1)}


def body_similarity(a: str, b: str) -> float:
    """5-gram Jaccard 유사도 (0.0~1.0). 공백은 비교 전에 제거한다."""
    sa, sb = body_shingles(a), body_shingles(b)
    return len(sa & sb) / max(1, len(sa | sb))


def _date_from_filename(name: str):
    match = re.match(r"(\d{4}-\d{2}-\d{2})-", name)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y-%m-%d").date()
    except ValueError:
        return None


def load_published_posts(
    days: int = HISTORY_DAYS,
    max_posts: int = HISTORY_MAX_POSTS,
    posts_dir: str | Path | None = None,
) -> list[tuple[str, str]]:
    """최근 `days`일 게시글을 (파일명, 원문) 목록으로 반환한다. 최신순.

    발행 파이프라인이 블로그 저장소 자체에서 실행되므로(로컬 체크아웃/ Actions
    checkout) GitHub API 대신 체크아웃된 _posts 를 읽는다. API 호출·토큰·rate
    limit 없이 실행 시점의 최신 상태를 그대로 본다. 파일명에 날짜가 없는 글은
    비교 대상에서 건너뛴다.
    """
    directory = Path(posts_dir or os.getenv("BLOG_POSTS_DIR") or (ROOT / "_posts"))
    if not directory.is_dir():
        logger.warning("[BODY-GUARD] 게시글 폴더가 없습니다: %s", directory)
        return []

    cutoff = datetime.now(KST).date() - timedelta(days=days)
    candidates = []
    for path in directory.glob("*.md"):
        post_date = _date_from_filename(path.name)
        if post_date is not None and post_date >= cutoff:
            candidates.append((post_date, path))
    candidates.sort(key=lambda item: (item[0], item[1].name), reverse=True)

    files = []
    for _, path in candidates[:max_posts]:
        try:
            files.append((path.name, path.read_text(encoding="utf-8", errors="ignore")))
        except OSError as exc:
            logger.warning("[BODY-GUARD] 게시글 읽기 건너뜀: %s (%s)", path.name, exc)
    return files


def _default_loader(days: int) -> list[tuple[str, str]]:
    return load_published_posts(days=days, max_posts=HISTORY_MAX_POSTS)


def _load_history(loader: HistoryLoader, days: int) -> tuple[list[tuple[str, set[str]]], bool]:
    try:
        files = loader(days)
    except Exception as exc:  # fail-open: 모듈 docstring 참고
        logger.warning("[BODY-GUARD] 게시글 이력 로딩 실패, 같은 회차만 비교합니다: %s", exc)
        return [], False
    if not files:
        logger.warning("[BODY-GUARD] 게시글 이력을 불러오지 못해 같은 회차만 비교합니다")
        return [], False
    return [(name, body_shingles(strip_front_matter(raw))) for name, raw in files], True


def _best_match(candidate: set[str], references: list[tuple[str, set[str]]]) -> tuple[float, str]:
    best_score, best_name = 0.0, ""
    for name, shingles in references:
        score = len(candidate & shingles) / max(1, len(candidate | shingles))
        if score > best_score:
            best_score, best_name = score, name
    return best_score, best_name


def apply_body_duplicate_guard(
    posts: list[dict],
    history: list[tuple[str, str]] | None = None,
    loader: HistoryLoader = _default_loader,
    threshold: float | None = None,
    days: int | None = None,
) -> tuple[list[dict], list[dict], dict]:
    """(통과, 차단, 요약)을 반환한다. `history`를 주면 파일 로딩을 건너뛴다."""
    threshold = threshold if threshold is not None else float(
        os.getenv("BODY_GUARD_THRESHOLD", BODY_SIMILARITY_THRESHOLD)
    )
    days = days if days is not None else int(os.getenv("BODY_GUARD_DAYS", HISTORY_DAYS))
    if history is None:
        references, loaded = _load_history(loader, days)
    else:
        references, loaded = [(name, body_shingles(strip_front_matter(raw))) for name, raw in history], True
    history_count = len(references)

    kept, blocked = [], []
    for post in (p for p in posts if not p.get("error")):
        candidate = body_shingles(post.get("content", ""))
        score, matched = _best_match(candidate, references)
        post["body_guard"] = {"pass": score < threshold, "similarity": round(score, 3), "matched": matched}
        if score >= threshold:
            blocked.append(post)
            logger.warning(
                "[BODY-GUARD] 발행 보류 '%s' ~ %s (유사도 %.3f)", post.get("title"), matched, score
            )
            continue
        kept.append(post)
        references.append((f"batch:{post.get('title', '')}", candidate))

    summary = {
        "threshold": threshold,
        "days": days,
        "history_loaded": loaded,
        "history_posts": history_count,
        "kept": len(kept),
        "blocked": len(blocked),
        "blocked_posts": [{"title": p.get("title"), **p["body_guard"]} for p in blocked],
    }
    return kept, blocked, summary
