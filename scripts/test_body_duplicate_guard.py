"""본문 근접 중복 검사(body_duplicate_guard) 회귀 테스트.

실행: python3 scripts/test_body_duplicate_guard.py
      (site-integrity 워크플로에서 실행. 외부 API/토큰 불필요)

1) 단위 검증: 템플릿 중복 차단, 같은 회차 중복 차단, 서로 다른 글 통과,
   이력 로딩 실패 시 fail-open, 오류 포스트 스킵, front matter 제거.
2) 실데이터 회귀: 현재 _posts 전체를 날짜순으로 재생(replay)해
   - 차단된 글은 독립 지표(SequenceMatcher)로도 거의 동일한 본문인지 (오탐 방지)
   - 통과한 글끼리는 임계값보다 충분히 낮은지 (미탐 확인)
   를 검사한다. 2026-08~10 중복 45편을 정리한 뒤에도 통과하도록,
   '중복 글이 몇 편이어야 한다'가 아니라 '차단은 진짜 복사본에만 일어난다'를 본다.
"""

import sys
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from agents.body_duplicate_guard import (  # noqa: E402
    BODY_SIMILARITY_THRESHOLD,
    body_shingles,
    apply_body_duplicate_guard,
    body_similarity,
    load_published_posts,
    strip_front_matter,
)

ORIGINAL_THRESHOLD = BODY_SIMILARITY_THRESHOLD


# ── 이전 결정적 템플릿이 만들던 본문 (주제만 바뀌고 문장은 그대로) ──────────────

def _template_body(subject: str, category: str) -> str:
    return f"""{subject}를 실제 생산라인에 적용할 때는 단순 장비 선정이나 단품 사양 비교만으로
결론을 내리기 어렵습니다. 자동화 설비는 제품 조건, 작업 순서, Cycle Time, 기구 구조,
제어 인터록, 검사, 안전, 유지보수와 상위 시스템이 하나의 시스템으로 맞물려야 합니다.

## 1. 현행 공정과 병목 계측
자동화의 출발점은 장비가 아니라 현재 공정입니다. 제품이 어디에서 공급되고 어떤
방향으로 정렬되는지, 작업자 개입 구간과 대기시간, 정상·비정상 Cycle Time, 품종
변경시간, 불량 발생 위치를 시간축으로 기록해야 합니다.

## 2. {category} 기구·설비 구조 핵심 검토
제품 공차, 파지면, 무게중심, EOAT 중량, Robot Reach·Moment·관성, 치구 반복정밀도와
유지보수 공간을 검토합니다. 기구 설계는 정상 제품뿐 아니라 위치 편차, 공차 누적,
자재 변형, 설비 정지 후 재기동과 유지보수 접근성을 포함해야 합니다.

## 3. 제어·통신 아키텍처
PLC·Servo·비전·상위 MES 사이의 신호 정의와 인터록을 먼저 문서화하고, 통신 단절 시
설비가 어느 상태로 정지하는지 시나리오로 검증합니다.

## 4. 사전 검증(PoC)과 FAT
핵심 불확실성은 PoC 또는 사전 시험으로 제거하고, FAT에서 확인할 항목을 측정
가능한 수치로 합의합니다.

## 5. 안전과 유지보수
비상정지, 안전문, 협동 작업 구간을 위험성 평가 결과와 함께 설계하고, 소모품 교체와
복구 절차를 문서로 남깁니다.

## 6. RFQ 요청 시 준비할 항목
제품 도면, 생산량, 택트 타임, 레이아웃, 기존 설비 인터페이스, 검사 기준, 납기와
예산 범위를 함께 전달하면 견적 편차를 줄일 수 있습니다.
"""


def _distinct_body(subject: str) -> str:
    return f"""{subject} 현장에서 자주 나오는 질문은 "어디까지 자동화해야 하는가"입니다.
답은 장비 목록이 아니라 손실이 발생하는 지점의 측정에서 나옵니다.

먼저 최근 4주간 정지 로그를 시간대별로 나눠 봅니다. 같은 시간대에 반복되는 정지가
있다면 그것은 작업자 숙련도 문제가 아니라 배치나 공급 방식의 문제일 가능성이 큽니다.
다음으로 재작업이 발생한 제품의 로트를 추적해, 특정 금형이나 특정 원자재 입고분에
집중되는지 확인합니다. 이 두 가지만으로도 투자 우선순위가 크게 달라집니다.

자동화 범위를 정할 때는 병목 설비 한 대를 먼저 고르고, 앞뒤 공정의 버퍼 크기를
함께 설계합니다. 병목만 자동화하면 앞 공정의 대기가 늘고, 뒤 공정은 굶게 됩니다.
버퍼는 재공품 비용과 정지 위험 사이의 trade-off이므로, 라인 정지 1분의 손실을
숫자로 합의한 뒤 결정하는 편이 안전합니다.

도입 후에는 같은 지표를 최소 8주간 유지해 개선이 실제로 남았는지 확인합니다.
초기 2주는 안정화 기간으로 보고 판단을 미루는 것이 좋습니다.
"""


TEMPLATE_A = _template_body("AMR 교차로 교통제어 도입 전 검토", "물류자동화")
TEMPLATE_B = _template_body("자동창고 입출고 병목 개선 방법", "물류자동화")
DISTINCT = _distinct_body("커넥티드 검사 공정")
UNRELATED = """## 배경
이 글은 중복 검사 테스트용으로 다른 글과 어휘·문장 구조를 공유하지 않습니다.

## 방법
현장 인터뷰 질문지를 만들고, 답변을 코드로 묶어 빈도를 세었습니다.
설문 문항은 12개이고 대상은 3개 공장 27명입니다.

## 결과와 한계
응답률이 낮아 일반화에는 한계가 있었지만, 반복되는 불만 두 가지를 확인했습니다.
"""


def _post(title: str, content: str) -> dict:
    return {"title": title, "content": content}


def it_should_strip_jekyll_front_matter() -> None:
    raw = "---\ntitle: x\ntags: [a]\n---\n# 본문\n내용"
    assert strip_front_matter(raw) == "\n# 본문\n내용", repr(strip_front_matter(raw))
    assert strip_front_matter("# 머리말 없음") == "# 머리말 없음"


def it_should_measure_template_bodies_as_duplicates() -> None:
    assert body_similarity(TEMPLATE_A, TEMPLATE_B) >= BODY_SIMILARITY_THRESHOLD, body_similarity(TEMPLATE_A, TEMPLATE_B)
    assert body_similarity(TEMPLATE_A, DISTINCT) < 0.1, body_similarity(TEMPLATE_A, DISTINCT)


def it_should_block_a_post_duplicating_published_history() -> None:
    kept, blocked, summary = apply_body_duplicate_guard(
        [_post("새 글", TEMPLATE_B)], history=[("2026-09-01-old.md", TEMPLATE_A)]
    )
    assert not kept and len(blocked) == 1, summary
    guard = blocked[0]["body_guard"]
    assert guard["pass"] is False and guard["matched"] == "2026-09-01-old.md", guard
    assert summary["blocked"] == 1 and summary["history_loaded"] is True, summary


def it_should_block_the_later_of_two_duplicates_in_one_run() -> None:
    posts = [_post("첫 글", TEMPLATE_A), _post("둘째 글", TEMPLATE_B)]
    kept, blocked, _ = apply_body_duplicate_guard(posts, history=[])
    assert [p["title"] for p in kept] == ["첫 글"], kept
    assert blocked[0]["body_guard"]["matched"] == "batch:첫 글", blocked


def it_should_keep_distinct_posts_in_one_run() -> None:
    posts = [_post("첫 글", TEMPLATE_A), _post("둘째 글", DISTINCT)]
    kept, blocked, summary = apply_body_duplicate_guard(posts, history=[("old.md", UNRELATED)])
    assert len(kept) == 2 and not blocked, summary["blocked_posts"]


def it_should_compare_bodies_with_front_matter_removed() -> None:
    published = ("2026-09-01-old.md", f"---\ntitle: 옛 글\ntags: [a]\n---\n{TEMPLATE_A}")
    kept, blocked, _ = apply_body_duplicate_guard([_post("새 글", TEMPLATE_B)], history=[published])
    assert not kept and blocked[0]["body_guard"]["similarity"] >= BODY_SIMILARITY_THRESHOLD, blocked


def it_should_fail_open_when_history_cannot_load() -> None:
    def broken_loader(days: int):
        raise RuntimeError("게시글 폴더 접근 불가")

    kept, blocked, summary = apply_body_duplicate_guard([_post("새 글", TEMPLATE_A)], loader=broken_loader)
    assert len(kept) == 1 and not blocked, summary
    assert summary["history_loaded"] is False and summary["history_posts"] == 0, summary


def it_should_report_empty_history_as_not_loaded() -> None:
    kept, _, summary = apply_body_duplicate_guard([_post("새 글", TEMPLATE_A)], loader=lambda days: [])
    assert len(kept) == 1 and summary["history_loaded"] is False, summary


def it_should_skip_posts_already_marked_as_errors() -> None:
    posts = [{"title": "실패", "error": "writer failed"}, _post("정상", TEMPLATE_A)]
    kept, blocked, _ = apply_body_duplicate_guard(posts, history=[])
    assert [p["title"] for p in kept] == ["정상"] and not blocked, kept


def it_should_not_false_positive_on_published_corpus() -> None:
    """현재 _posts 전체를 날짜순으로 재생: 차단은 진짜 복사본에만, 통과분은 충분히 낮게."""
    files = load_published_posts(days=36500, max_posts=10000)
    assert len(files) > 100, f"_posts 게시글을 읽지 못했습니다: {len(files)}편"

    # 오래된 글부터 순서대로 넣어, 뒤에 나온 복사본이 차단되도록 한다.
    ordered = list(reversed(files))
    posts = [{"title": name, "content": strip_front_matter(raw)} for name, raw in ordered]
    bodies = {p["title"]: p["content"] for p in posts}

    kept, blocked, summary = apply_body_duplicate_guard(posts, history=[])

    # (1) 오탐 방지: 차단된 글은 독립 지표(문자열 유사도)로도 거의 같은 본문이어야 한다.
    #     실측: 차단 739쌍 ratio 0.847~1.000, 통과분 최대 ratio 0.54 → 0.8은 빈 구간.
    for post in blocked:
        guard = post["body_guard"]
        matched_name = guard["matched"].removeprefix("batch:")
        reference = bodies.get(matched_name)
        assert reference is not None, (post["title"], guard)
        ratio = SequenceMatcher(
            None,
            "".join(post["content"].split()),
            "".join(reference.split()),
            autojunk=False,
        ).ratio()
        assert ratio >= 0.8, f"오탐 의심: {post['title']} ~ {guard['matched']} (유사도 {guard['similarity']}, ratio {ratio:.3f})"

    # (2) 차단 규모 상한: 임계값 회귀로 정상 글이 무더기 차단되면 실패시킨다.
    assert len(blocked) <= len(posts) * 0.2, f"{len(blocked)}/{len(posts)}편 차단 — 임계값 확인 필요"

    # (3) 미탐 확인: 통과한 글끼리의 최대 유사도는 임계값보다 확실히 낮아야 한다.
    closest, closest_pair = 0.0, None
    kept_shingles = [(p["title"], body_shingles(p["content"])) for p in kept]
    for i, (title_a, set_a) in enumerate(kept_shingles):
        for title_b, set_b in kept_shingles[i + 1:]:
            score = len(set_a & set_b) / max(1, len(set_a | set_b))
            if score > closest:
                closest, closest_pair = score, (title_a, title_b)
    assert closest < BODY_SIMILARITY_THRESHOLD * 0.5, f"통과분 중 유사도 {closest:.3f}: {closest_pair}"

    print(
        f"CORPUS REPLAY: posts={len(posts)} blocked={len(blocked)} kept={len(kept)} "
        f"closest_allowed_pair={closest:.3f} history_loaded={summary['history_loaded']}"
    )
    for post in blocked[:5]:
        guard = post["body_guard"]
        print(f"  blocked: {post['title'][:60]} ~ {guard['matched'][:60]} ({guard['similarity']})")


def main() -> None:
    it_should_strip_jekyll_front_matter()
    it_should_measure_template_bodies_as_duplicates()
    it_should_block_a_post_duplicating_published_history()
    it_should_block_the_later_of_two_duplicates_in_one_run()
    it_should_keep_distinct_posts_in_one_run()
    it_should_compare_bodies_with_front_matter_removed()
    it_should_fail_open_when_history_cannot_load()
    it_should_report_empty_history_as_not_loaded()
    it_should_skip_posts_already_marked_as_errors()
    it_should_not_false_positive_on_published_corpus()
    print("BODY DUPLICATE GUARD TESTS: PASS")
    print(f"threshold={ORIGINAL_THRESHOLD}")


if __name__ == "__main__":
    main()
