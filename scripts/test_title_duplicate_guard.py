"""제목·주제 중복 가드(title_duplicate_guard) 회귀 테스트.

실행: python3 scripts/test_title_duplicate_guard.py
      (site-integrity 워크플로에서 실행. 표준 라이브러리만 사용)

2026-12-26 에 실제로 재발행된 세 건을 회귀 사례로 고정한다.
  - '공정 자동화 견적 요청 시 반드시 준비해야 할 기술 자료 체크리스트'
    → 2026-12-08 글과 제목 완전 일치
  - 'AMR 도입 전 필수 관문, 물류 동선 분석과 데이터 기반 접근법'
    → 12-23~25 AMR 시리즈와 유사 제목
  - '스마트팩토리 설비 예지보전 센서 선정 기준과 스펙 비교 가이드'
    → 12-17 예지보전 시리즈와 유사 제목
같은 시리즈의 키워드 변형('AMR 도입 전 물류 동선 분석' 등)도 주제 선정 전에
걸러지는지 함께 본다.
"""

import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from agents.title_duplicate_guard import (  # noqa: E402
    apply_title_duplicate_guard,
    content_tokens,
    find_covered_topic,
    find_duplicate_title,
    load_published_titles,
    normalize_title,
    recent_titles_from,
    title_metrics,
)

TODAY = "2026-12-26"
TODAY_TITLES = [
    "스마트팩토리 설비 예지보전 센서 선정 기준과 스펙 비교 가이드",
    "공정 자동화 견적 요청 시 반드시 준비해야 할 기술 자료 체크리스트",
    "AMR 도입 전 필수 관문, 물류 동선 분석과 데이터 기반 접근법",
]
TODAY_KEYWORDS = [
    "공정 자동화 견적 요청 시 준비할 자료",
    "AMR 도입 전 물류 동선 분석",
    "설비 예지보전 센서 선정",
]
EXACT_OLD_TITLE = "공정 자동화 견적 요청 시 반드시 준비해야 할 기술 자료 체크리스트"


def _records():
    return load_published_titles()


def _history_excluding_today():
    return [r for r in _records() if not r.filename.startswith(TODAY)]


def _load_evergreen_topics() -> list[str]:
    """config/settings.yaml 의 trend.evergreen_topics (PyYAML 없이도 동작)."""
    text = (ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    block = text.split("evergreen_topics:", 1)[1].split("\nwriter:", 1)[0]
    return [
        json.loads(line.strip()[2:].strip())
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]


def it_should_normalize_titles() -> None:
    assert normalize_title("  공정 자동화 견적 요청 시: 반드시! ") == normalize_title(
        "공정자동화 견적요청시 반드시"
    )
    assert normalize_title("AMR vs AGV") == "amrvsagv"
    assert normalize_title("ＡＩ 검사") == "ai검사"  # NFKC 전각 → 반각


def it_should_drop_frame_words_but_keep_topic_tokens() -> None:
    tokens = content_tokens("AMR 도입 전 필수 관문, 물류 동선 분석과 데이터 기반 접근법")
    assert {"amr", "물류", "동선"} <= tokens
    assert "도입" not in tokens and "분석" not in tokens and "접근법" not in tokens


def it_should_block_exact_title_even_outside_recent_window() -> None:
    history = ["2026-12-08-old.md"]
    all_titles = [EXACT_OLD_TITLE]
    found = find_duplicate_title(
        "공정 자동화 견적 요청 시 반드시 준비해야 할 기술 자료 체크리스트",
        all_titles, recent_titles=[],
    )
    assert found and found["reason"] == "exact_title", found


def it_should_block_amr_series_variant_title() -> None:
    previous = "AMR 도입 전 필수 관문, 현장 물류 동선 분석과 병목 구간 진단 방법"
    candidate = "AMR 도입 전 필수 관문, 물류 동선 분석과 데이터 기반 접근법"
    found = find_duplicate_title(candidate, [previous], [previous])
    assert found and found["reason"] == "similar_title", found
    assert found["ratio"] >= 0.6 and found["token_containment"] >= 0.6, found


def it_should_block_predictive_maintenance_series_variant_title() -> None:
    previous = "공장자동화 설비 예지보전 센서 선정 기준과 적용 공정별 가이드"
    candidate = "스마트팩토리 설비 예지보전 센서 선정 기준과 스펙 비교 가이드"
    found = find_duplicate_title(candidate, [previous], [previous])
    assert found and found["reason"] == "similar_title", found


def it_should_block_today_keywords_as_covered_topics() -> None:
    recent = recent_titles_from(_history_excluding_today())
    for keyword in TODAY_KEYWORDS:
        found = find_covered_topic(keyword, recent)
        assert found, f"오늘 키워드가 걸러지지 않음: {keyword}"
    assert find_covered_topic("공정 자동화 견적 요청 시 준비할 자료", recent)["matched"]


def it_should_not_false_positive_on_distinct_topics() -> None:
    recent = [
        "컨베이어 라인 택트타임 계산 및 공정 병목 현상 개선 방법",
        "AOI 검사 장비 선정 기준: 현장 도입 전 반드시 확인해야 할 기술 사양",
        "협동로봇 팔레타이징 도입 체크리스트: 현장 검토 사항",
    ]
    for topic in ["GTP 피킹 시스템 도입 검토", "포토센서 오감지 원인과 설치 보정",
                  "설비 안전 인터락 회로 설계 원칙", "SPC 관리도를 이용한 공정 품질 감시"]:
        assert find_covered_topic(topic, recent) is None, topic
        assert find_duplicate_title(topic, recent, recent) is None, topic


def it_should_compare_titles_within_one_batch() -> None:
    posts = [
        {"title": "용접 비드 비전 검사 조명과 카메라 배치"},
        {"title": "용접 비드 비전 검사 조명과 카메라 배치 방법"},
    ]
    kept, blocked, summary = apply_title_duplicate_guard(posts, history=[("old.md", "컨베이어 정지 원인")])
    assert [p["title"] for p in kept] == [posts[0]["title"]], kept
    assert blocked and blocked[0]["title_guard"]["matched"].startswith("용접 비드"), blocked
    assert summary["blocked"] == 1


def it_should_fail_open_when_history_cannot_load() -> None:
    def broken_loader():
        raise RuntimeError("_posts 접근 불가")

    kept, blocked, summary = apply_title_duplicate_guard(
        [{"title": "설비 제어반 발열량 계산과 패널 쿨러 용량 선정"}], loader=broken_loader
    )
    assert len(kept) == 1 and not blocked, summary
    assert summary["history_loaded"] is False


def it_should_skip_error_posts() -> None:
    kept, blocked, _ = apply_title_duplicate_guard(
        [{"title": "실패", "error": "writer failed"}, {"title": "설비 고장 코드 체계와 이력 관리 방법"}],
        history=[("old.md", "전혀 다른 글")],
    )
    assert [p["title"] for p in kept] == ["설비 고장 코드 체계와 이력 관리 방법"] and not blocked


def it_should_keep_configured_evergreen_topics_mutually_distinct() -> None:
    topics = _load_evergreen_topics()
    assert len(topics) >= 60, f"상시 주제가 부족합니다: {len(topics)}개"
    assert len(set(topics)) == len(topics), "상시 주제 중복"
    clashes = []
    for i, a in enumerate(topics):
        for b in topics[i + 1:]:
            found = find_duplicate_title(a, [b], [b])
            if found:
                clashes.append((a, b, found["reason"]))
    assert not clashes, f"상시 주제끼리 겹침: {clashes[:5]}"


def it_should_block_live_today_duplicates() -> None:
    """실제 _posts 기준: 오늘 재발행된 세 건이 기존 글과 겹쳐 차단되는지."""
    records = _history_excluding_today()
    if len(records) < 60:
        print("SKIP live corpus check: _posts 가짐이 부족함")
        return
    all_titles = [r.title for r in records]
    recent = recent_titles_from(records)
    reasons = {}
    for title in TODAY_TITLES:
        found = find_duplicate_title(title, all_titles, recent)
        assert found, f"오늘 중복 제목이 걸러지지 않음: {title}"
        reasons[title] = found
    if any(normalize_title(t) == normalize_title(EXACT_OLD_TITLE) for t in all_titles):
        assert reasons[TODAY_TITLES[1]]["reason"] == "exact_title", reasons[TODAY_TITLES[1]]
    print("LIVE TITLE CHECK:")
    for title, found in reasons.items():
        print(f"  blocked [{found['reason']}] {title[:44]} ~ {found['matched'][:40]} (ratio={found['ratio']})")

    # 날짜별 재생: 오늘을 제외한 최근 60편 기준으로, 12월 시리즈 중복이 실제로 잡히는지 분포만 확인
    flagged = 0
    for r in records[:60]:
        if find_duplicate_title(r.title, [x.title for x in records if x.filename != r.filename][:200],
                                [x.title for x in records if x.filename != r.filename][:60]):
            flagged += 1
    print(f"LIVE RECENT-60: flagged={flagged}/60 (같은 시리즈 변형 제목)")


def main() -> None:
    it_should_normalize_titles()
    it_should_drop_frame_words_but_keep_topic_tokens()
    it_should_block_exact_title_even_outside_recent_window()
    it_should_block_amr_series_variant_title()
    it_should_block_predictive_maintenance_series_variant_title()
    it_should_block_today_keywords_as_covered_topics()
    it_should_not_false_positive_on_distinct_topics()
    it_should_compare_titles_within_one_batch()
    it_should_fail_open_when_history_cannot_load()
    it_should_skip_error_posts()
    it_should_keep_configured_evergreen_topics_mutually_distinct()
    it_should_block_live_today_duplicates()
    print("TITLE DUPLICATE GUARD TESTS: PASS")


if __name__ == "__main__":
    main()
