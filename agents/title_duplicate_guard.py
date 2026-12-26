"""발행 전 제목·주제 중복 검사.

기존 파이프라인은 본문 유사도(BODY-GUARD)만 봤고 제목·주제는 검사하지 않았다.
그래서 설정의 상시 주제(config trend.evergreen_topics)가 최근 글 제목과 다른
문장으로 쓰이면("공정 자동화 견적 요청 시 준비할 자료" → "... 반드시 준비해야 할
기술 자료 체크리스트") 겹침이 감지되지 않아, 같은 시리즈가 매일 새 제목으로
다시 발행됐다(2026-12-26: 12-08 글과 제목이 글자 그대로 같은 글이 재발행).

이 모듈은 두 지점에서 막는다.
  1) 주제 선정 단계 — 후보 키워드가 최근 글 제목에 이미 다뤄진 주제인지 검사
     (`find_covered_topic`). 걸리면 후보에서 빼고 다른 상시 주제로 채운다.
  2) 발행 직전 — 작성된 최종 제목이 기존 글과 같은지 검사
     (`apply_title_duplicate_guard`). 정규화 완전 일치는 전체 기간, 유사 제목은
     최근 N편(기본 60편)을 기준으로 본다. 최근 기준을 두는 이유는 상시 주제를
     오래 뒤에 다시 쓰는 것은 허용하기 위해서다.

지표 (제목 정규화: NFKC·소문자·공백/기호 제거)
  - 완전 일치: 정규화 문자열이 같음.
  - 유사 제목: SequenceMatcher 비율, 문자 2-gram Jaccard, 내용 토큰(조사·제목 상용어
    제외) 포함률 중 하나라도 임계값 이상.
  - 주제 커버: 후보 키워드의 문자 2-gram/내용 토큰이 기존 제목에 얼마나 들어 있는지.
    키워드는 제목보다 짧으므로 Jaccard 대신 포함률(coverage)을 쓴다.

게시글 이력 로딩은 fail-open 이다. _posts 를 읽지 못해도 같은 회차 글끼리는
계속 비교하고, 로딩 실패만으로 발행을 막지 않는다(BODY-GUARD 와 같은 원칙).
"""

import logging
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ROOT = Path(__file__).parent.parent
KST = ZoneInfo("Asia/Seoul")

# 최근 N편(발행일 최신순) 제목과 비교한다. 상시 주제 60여 개를 3편/회로 돌리면
# 한 주제가 최근 60편 밖으로 밀려난 뒤 다시 쓰인다.
RECENT_POSTS = 60

TITLE_RATIO_THRESHOLD = 0.6        # SequenceMatcher 비율 (정규화 문자열)
TITLE_NGRAM_JACCARD_THRESHOLD = 0.45
TITLE_TOKEN_CONTAINMENT_THRESHOLD = 0.6
TITLE_TOKEN_MIN_OVERLAP = 3        # 토큰 2개만 겹치는 짧은 제목의 오탐 방지
TOPIC_NGRAM_COVERAGE_THRESHOLD = 0.7
TOPIC_TOKEN_COVERAGE_THRESHOLD = 0.75
NGRAM_SIZE = 2
MIN_TOPIC_LENGTH = 3               # 정규화 키워드가 이보다 짧으면 토큰/ngram 규칙 생략

# 제목에서 주제를 가리지 않는 상용어(프레임). 실무 판단의 대상이 되는 명사
# (설비, 센서, 진동, 원인, 불량 등)는 넣지 않는다.
STOPWORDS = frozenset({
    "도입", "전", "후", "시", "반드시", "꼭", "위한", "위해", "현장", "핵심", "필수",
    "방법", "가이드", "체크리스트", "기준", "선정", "선택", "비교", "분석", "접근법",
    "노하우", "정리", "방안", "실무", "사례", "자료", "목록", "리스트", "방식", "단계",
    "포인트", "전략", "검토", "사항", "확인", "준비", "요청", "검증", "진단", "파악",
    "개선", "향상", "높이는", "높이기", "줄이는", "줄이기", "최적화", "구축", "활용",
    "운영", "관리", "설계", "계산", "이해", "알아보기", "총정리", "완벽", "완전", "쉬운",
    "쉽게", "초보", "기본", "기초", "3가지", "4가지", "5가지", "및", "그리고", "어떤",
    "어떻게", "무엇", "모든", "함께", "대한", "통한", "있는", "해야", "할", "하는", "것",
    "가이드라인", "프로세스", "체계", "방법론", "문제", "해결", "대책", "방지", "vs",
})

# 조사는 토큰에서 떼어내지 않고("온도"→"온" 같은 훼손 방지) 맞춤 비교할 때만 허용한다.
PARTICLES = (
    "에서는", "으로는", "에서", "으로", "에게", "까지", "부터", "처럼", "보다",
    "은", "는", "이", "가", "을", "를", "의", "에", "로", "와", "과", "도", "만",
)

_SPLIT = re.compile(r"[\s,./·:;()\[\]{}「」『』\"'?!~\-–—_+&·]+")
_CLEAN = re.compile(r"[^\w가-힣]")
_DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})-")

Loader = Callable[[], list["PostTitle"]]


@dataclass(frozen=True)
class PostTitle:
    filename: str
    date: date | None
    title: str
    author: str = ""


def normalize_title(text: str) -> str:
    """비교용 정규화: NFKC, 소문자, 공백·문장부호 제거."""
    normalized = unicodedata.normalize("NFKC", text or "").lower()
    return _CLEAN.sub("", normalized)


def _ngrams(normalized: str, size: int = NGRAM_SIZE) -> set[str]:
    return {normalized[i:i + size] for i in range(len(normalized) - size + 1)}


def content_tokens(text: str) -> set[str]:
    """제목 상용어·조사를 뺀 내용 토큰 집합.

    토큰에서 조사를 떼어내지 않는다("해상도"→"해상" 같은 훼손 방지).
    조사가 붙은 토큰은 `_tokens_match` 에서 맞춤 비교한다.
    """
    normalized_text = unicodedata.normalize("NFKC", text or "").lower()
    tokens = set()
    for word in _SPLIT.split(normalized_text):
        word = _CLEAN.sub("", word)
        if not word or word in STOPWORDS or _is_stopword_with_particle(word):
            continue
        tokens.add(word)
    return tokens


def _is_stopword_with_particle(word: str) -> bool:
    for particle in PARTICLES:
        if len(word) > len(particle) + 1 and word.endswith(particle):
            if word[:-len(particle)] in STOPWORDS:
                return True
    return False


def _tokens_match(a: str, b: str) -> bool:
    if a == b:
        return True
    for particle in PARTICLES:
        if len(a) > len(particle) + 1 and a.endswith(particle) and a[:-len(particle)] == b:
            return True
        if len(b) > len(particle) + 1 and b.endswith(particle) and b[:-len(particle)] == a:
            return True
    return False


def _token_overlap(a: set[str], b: set[str]) -> int:
    matched_b = set()
    overlap = 0
    for token_a in a:
        for token_b in b:
            if token_b in matched_b:
                continue
            if _tokens_match(token_a, token_b):
                matched_b.add(token_b)
                overlap += 1
                break
    return overlap


def title_metrics(candidate: str, reference: str) -> dict:
    """제목 쌍의 유사도 지표."""
    norm_a, norm_b = normalize_title(candidate), normalize_title(reference)
    ratio = SequenceMatcher(None, norm_a, norm_b, autojunk=False).ratio()
    grams_a, grams_b = _ngrams(norm_a), _ngrams(norm_b)
    ngram_jaccard = len(grams_a & grams_b) / max(1, len(grams_a | grams_b))

    tokens_a, tokens_b = content_tokens(candidate), content_tokens(reference)
    overlap = _token_overlap(tokens_a, tokens_b)
    smallest = min(len(tokens_a), len(tokens_b))
    token_containment = overlap / smallest if smallest >= 2 else 0.0
    return {
        "ratio": round(ratio, 3),
        "ngram_jaccard": round(ngram_jaccard, 3),
        "token_containment": round(token_containment, 3),
        "token_overlap": overlap,
    }


def find_duplicate_title(
    title: str,
    all_titles: Iterable[str],
    recent_titles: Iterable[str] | None = None,
) -> dict | None:
    """기존 제목과 겹치면 근거 dict 를, 아니면 None 을 반환한다.

    완전 일치는 all_titles 전체에, 유사 제목은 recent_titles(없으면 all_titles)에 본다.
    """
    norm_title = normalize_title(title)
    if not norm_title:
        return None

    for existing in all_titles:
        if normalize_title(existing) == norm_title:
            return {
                "reason": "exact_title",
                "matched": existing,
                "ratio": 1.0,
                "ngram_jaccard": 1.0,
                "token_containment": 1.0,
                "token_overlap": 0,
            }

    best = None
    for existing in (recent_titles if recent_titles is not None else all_titles):
        metrics = title_metrics(title, existing)
        triggered = (
            metrics["ratio"] >= TITLE_RATIO_THRESHOLD
            or metrics["ngram_jaccard"] >= TITLE_NGRAM_JACCARD_THRESHOLD
            or (metrics["token_containment"] >= TITLE_TOKEN_CONTAINMENT_THRESHOLD
                and metrics["token_overlap"] >= TITLE_TOKEN_MIN_OVERLAP)
        )
        if not triggered:
            continue
        if best is None or metrics["ratio"] > best["ratio"]:
            best = {"reason": "similar_title", "matched": existing, **metrics}
    return best


def topic_metrics(keyword: str, title: str) -> dict:
    """후보 키워드가 기존 제목에 얼마나 들어 있는지(포함률)."""
    norm_keyword, norm_title = normalize_title(keyword), normalize_title(title)
    if not norm_keyword or len(norm_keyword) < MIN_TOPIC_LENGTH:
        return {"ngram_coverage": 0.0, "token_coverage": 0.0}
    keyword_grams = _ngrams(norm_keyword)
    ngram_coverage = len(keyword_grams & _ngrams(norm_title)) / max(1, len(keyword_grams))

    keyword_tokens = content_tokens(keyword)
    title_tokens = content_tokens(title)
    token_coverage = (
        _token_overlap(keyword_tokens, title_tokens) / len(keyword_tokens)
        if len(keyword_tokens) >= 2 else 0.0
    )
    return {
        "ngram_coverage": round(ngram_coverage, 3),
        "token_coverage": round(token_coverage, 3),
    }


def find_covered_topic(keyword: str, recent_titles: Iterable[str]) -> dict | None:
    """상시/트렌드 후보 키워드가 최근 글에서 이미 다뤄졌으면 근거 dict, 아니면 None."""
    norm_keyword = normalize_title(keyword)
    if not norm_keyword:
        return None

    best = None
    for title in recent_titles:
        if normalize_title(title) == norm_keyword:
            return {
                "reason": "exact_title",
                "matched": title,
                "ngram_coverage": 1.0,
                "token_coverage": 1.0,
            }
        metrics = topic_metrics(keyword, title)
        triggered = (
            metrics["ngram_coverage"] >= TOPIC_NGRAM_COVERAGE_THRESHOLD
            or metrics["token_coverage"] >= TOPIC_TOKEN_COVERAGE_THRESHOLD
        )
        if not triggered:
            continue
        score = max(metrics["ngram_coverage"], metrics["token_coverage"])
        if best is None or score > max(best["ngram_coverage"], best["token_coverage"]):
            best = {"reason": "similar_topic", "matched": title, **metrics}
    return best


# ─── 발행 글 제목 이력 ────────────────────────────────────────────────────────

def _parse_front_matter(raw: str) -> dict:
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    values = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line and not line.startswith(" "):
            key, value = line.split(":", 1)
            values[key.strip()] = value.strip().strip("'\"")
    return values


def _date_from_filename(name: str) -> date | None:
    match = _DATE_PREFIX.match(name)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y-%m-%d").date()
    except ValueError:
        return None


def posts_dir() -> Path:
    return Path(os.getenv("BLOG_POSTS_DIR") or (ROOT / "_posts"))


def load_published_titles(directory: str | Path | None = None) -> list[PostTitle]:
    """_posts 전체의 (파일명, 날짜, 제목, 작성자) 목록. 최신순. 실패는 호출부에서 처리."""
    target = Path(directory) if directory else posts_dir()
    records = []
    for path in target.glob("*.md"):
        try:
            meta = _parse_front_matter(path.read_text(encoding="utf-8", errors="ignore"))
        except OSError as exc:
            logger.warning("[TITLE-GUARD] 게시글 읽기 건너뜀: %s (%s)", path.name, exc)
            continue
        title = meta.get("title", "").strip()
        if not title:
            continue
        records.append(PostTitle(
            filename=path.name,
            date=_date_from_filename(path.name),
            title=title,
            author=meta.get("author", ""),
        ))
    records.sort(key=lambda item: (item.date or date.min, item.filename), reverse=True)
    return records


def _default_loader() -> list[PostTitle]:
    return load_published_titles()


def recent_titles_from(records: list[PostTitle], limit: int = RECENT_POSTS) -> list[str]:
    """최신순 레코드에서 최근 limit편의 제목."""
    return [record.title for record in records[:limit]] if limit else [record.title for record in records]


def apply_title_duplicate_guard(
    posts: list[dict],
    history: list[tuple[str, str]] | None = None,
    loader: Loader = _default_loader,
    recent_posts: int | None = None,
) -> tuple[list[dict], list[dict], dict]:
    """(통과, 차단, 요약)을 반환한다.

    history: [(파일명, 제목)] 을 주면 _posts 로딩을 건너쓴다.
    같은 회차에서 먼저 통과한 제목도 비교 대상에 넣는다.
    """
    recent_posts = recent_posts if recent_posts is not None else int(
        os.getenv("TITLE_GUARD_RECENT_POSTS", RECENT_POSTS)
    )
    loaded = False
    if history is not None:
        all_titles = [title for _, title in history]
        loaded = bool(history)
    else:
        try:
            records = loader()
            all_titles = [record.title for record in records]
            loaded = bool(records)
        except Exception as exc:  # fail-open: 모듈 docstring 참고
            logger.warning("[TITLE-GUARD] 게시글 제목 이력 로딩 실패, 같은 회차만 비교합니다: %s", exc)
            all_titles = []
    recent = all_titles[:recent_posts] if recent_posts else list(all_titles)

    kept, blocked = [], []
    batch_titles: list[str] = []
    for post in (p for p in posts if not p.get("error")):
        title = post.get("title", "")
        duplicate = find_duplicate_title(title, all_titles + batch_titles, recent + batch_titles)
        post["title_guard"] = {"pass": duplicate is None, **(duplicate or {})}
        if duplicate:
            blocked.append(post)
            logger.warning(
                "[TITLE-GUARD] 발행 보류 '%s' ~ '%s' (%s, ratio=%s)",
                title, duplicate["matched"], duplicate["reason"], duplicate["ratio"],
            )
            continue
        kept.append(post)
        batch_titles.append(title)

    summary = {
        "recent_posts": recent_posts,
        "history_posts": len(all_titles),
        "history_loaded": loaded,
        "kept": len(kept),
        "blocked": len(blocked),
        "blocked_posts": [
            {
                "title": p.get("title"),
                "matched": p["title_guard"].get("matched"),
                "reason": p["title_guard"].get("reason"),
                "ratio": p["title_guard"].get("ratio"),
            }
            for p in blocked
        ],
    }
    return kept, blocked, summary
