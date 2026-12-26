"""하루 발행 상한 가드(daily_publish_guard) 회귀 테스트.

실행: python3 scripts/test_daily_publish_guard.py
      (site-integrity 워크플로에서 실행. 표준 라이브러리만 사용)

지연 실행된 schedule cron 과 수동 workflow_dispatch 가 같은 날 겹쳐 하루 6편을
발행하던 문제(2026-12-17·19·22·24)를 막는지 확인한다.

추가(Codex P2): 이전 실행이 1~2편만 발행해 상한에 닿지 않은 채 끝났을 때
다음 실행이 남은 허용량(limit - published)을 넘겨 발행하지 않는지도 확인한다.
"""

import contextlib
import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from agents.daily_publish_guard import (  # noqa: E402
    AUTO_AUTHOR,
    check_daily_limit,
    limit_batch_to_allowance,
    published_auto_posts_on,
    remaining_daily_allowance,
)


def _write_post(directory: Path, name: str, author: str = AUTO_AUTHOR) -> None:
    (directory / name).write_text(
        f"---\nlayout: post\ntitle: 테스트 글\ndate: 2026-12-26 09:00:00 +0900\nauthor: {author}\n---\n본문\n",
        encoding="utf-8",
    )


def it_should_count_only_auto_posts_on_the_day() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        _write_post(d, "2026-12-26-첫-글.md")
        _write_post(d, "2026-12-26-둘째-글.md")
        _write_post(d, "2026-12-26-셋째-글.md")
        _write_post(d, "2026-12-25-어제-글.md")
        _write_post(d, "2026-12-26-사람-글.md", author="아진네트웍스 기술팀")

        files = published_auto_posts_on(date(2026, 12, 26), d)
        assert len(files) == 3 and all(f.startswith("2026-12-26-") for f in files), files
        assert "2026-12-26-사람-글.md" not in files

        reached = check_daily_limit(today=date(2026, 12, 26), limit=3, directory=d)
        assert reached["reached"] is True and reached["published"] == 3, reached
        assert reached["limit"] == 3 and reached["date"] == "2026-12-26"

        below = check_daily_limit(today=date(2026, 12, 26), limit=4, directory=d)
        assert below["reached"] is False, below

        next_day = check_daily_limit(today=date(2026, 12, 27), limit=3, directory=d)
        assert next_day["reached"] is False and next_day["published"] == 0, next_day


def it_should_not_block_the_first_run_of_the_day() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        _write_post(d, "2026-12-25-어제-글.md")
        result = check_daily_limit(today=date(2026, 12, 26), limit=3, directory=d)
        assert result["reached"] is False and result["published"] == 0, result


def it_should_fail_open_when_directory_is_missing() -> None:
    result = check_daily_limit(today=date(2026, 12, 26), limit=3, directory=ROOT / "없는폴더")
    assert result["reached"] is False and result["published"] == 0, result


def it_should_mark_2026_12_26_live_posts_reached() -> None:
    """실제 _posts: 2026-12-26 자동 발행분이 3편이면 상한 도달로 판정."""
    posts_dir = ROOT / "_posts"
    files = published_auto_posts_on(date(2026, 12, 26), posts_dir)
    if not files:
        print("SKIP live check: 2026-12-26 발행분이 _posts 에 없음 (정리 후)")
        return
    result = check_daily_limit(today=date(2026, 12, 26), limit=len(files), directory=posts_dir)
    assert result["reached"] is True and result["published"] == len(files), result
    print(f"LIVE DAILY CHECK: 2026-12-26 auto posts={len(files)} -> limit {len(files)} reached={result['reached']}")


def it_should_count_remaining_allowance_and_trim_batch() -> None:
    daily = {"limit": 3, "published": 2}
    assert remaining_daily_allowance(daily) == 1, daily
    assert remaining_daily_allowance({"limit": 3, "published": 3}) == 0
    assert remaining_daily_allowance({"limit": 1, "published": 0}) == 1

    kept, trimmed = limit_batch_to_allowance(["a", "b", "c"], daily)
    assert kept == ["a"] and trimmed == 2, (kept, trimmed)
    kept, trimmed = limit_batch_to_allowance(["a", "b", "c"], {"limit": 3, "published": 0})
    assert kept == ["a", "b", "c"] and trimmed == 0, (kept, trimmed)
    kept, trimmed = limit_batch_to_allowance(["a", "b", "c"], {"limit": 3, "published": 3})
    assert kept == [] and trimmed == 3, (kept, trimmed)
    # dry-run 등 daily 가 없으면 그대로 둔다
    kept, trimmed = limit_batch_to_allowance(["a", "b"], None)
    assert kept == ["a", "b"] and trimmed == 0, (kept, trimmed)


def _import_run_agent():
    """run_agent 의 외부 의존성(dotenv 등)이 없는 환경이면 None 을 돌려주고 건넌다."""
    try:
        from scripts import run_agent
        return run_agent
    except ImportError as error:
        print(f"SKIP pipeline integration check: {error}")
        return None


def _run_pipeline_with_stubs(run_agent, daily: dict, topic_count: int = 3, writer_returns: int | None = None) -> tuple[dict, dict]:
    """run_full_pipeline 을 외부 API 없이 돌려 (summary, captured) 반환."""
    captured: dict = {}

    def fake_trend():
        return [
            {"keyword": f"주제{i}", "angle": "a", "reason": "r", "estimated_search_volume": "medium"}
            for i in range(topic_count)
        ]

    def fake_writer(topics):
        captured["writer_topics"] = [t["keyword"] for t in topics]
        count = writer_returns if writer_returns is not None else len(topics)
        return [
            {"title": f"제목{i}", "keyword": f"주제{i}", "content": "본문"}
            for i in range(count)
        ]

    def fake_reviewer(posts):
        return [{**p, "review_result": {"pass": True, "total_score": 90}} for p in posts]

    def fake_body_guard(posts):
        return list(posts), [], {
            "kept": len(posts), "blocked": 0, "history_posts": 0,
            "history_loaded": True, "threshold": 0.5,
        }

    def fake_title_guard(posts):
        return list(posts), [], {
            "kept": len(posts), "blocked": 0, "history_posts": 0,
            "history_loaded": True, "recent_posts": 60,
        }

    def fake_publisher(posts, dry_run=False):
        captured["published"] = [p["title"] for p in posts]
        return [
            {"action": "일괄 커밋", "commit_url": "https://example.test/commit", "blog_url": "https://example.test/blog"}
            for _ in posts
        ]

    patches = {
        "check_daily_limit": lambda: dict(daily),
        "run_trend_agent": fake_trend,
        "run_writer_agent": fake_writer,
        "run_reviewer_agent": fake_reviewer,
        "apply_body_duplicate_guard": fake_body_guard,
        "apply_title_duplicate_guard": fake_title_guard,
        "run_github_publisher": fake_publisher,
    }
    with contextlib.ExitStack() as stack:
        for name, replacement in patches.items():
            stack.enter_context(mock.patch.object(run_agent, name, replacement))
        summary = run_agent.run_full_pipeline(dry_run=False, platform="github")
    return summary, captured


def it_should_allow_only_remaining_allowance_after_a_partial_run() -> None:
    """2편 발행된 날의 다음 실행: 주제 1개만 쓰고 1편만 발행해야 한다 (3편이면 총 5편)."""
    run_agent = _import_run_agent()
    if run_agent is None:
        return

    daily = {"date": "2026-12-26", "limit": 3, "published": 2, "reached": False, "files": ["a.md", "b.md"]}
    summary, captured = _run_pipeline_with_stubs(run_agent, daily, topic_count=3)
    assert captured["writer_topics"] == ["주제0"], captured
    assert captured["published"] == ["제목0"], captured
    assert summary["stages"]["daily_guard"]["remaining"] == 1, summary["stages"]["daily_guard"]
    assert summary["stages"]["trend"]["capped_from"] == 3, summary["stages"]["trend"]
    assert summary["stages"]["publisher"]["published"] == 1, summary["stages"]["publisher"]

    # 첫 실행에 DAILY_PUBLISH_LIMIT=1 이어도 1편만 쓴다
    summary, captured = _run_pipeline_with_stubs(
        run_agent,
        {"date": "2026-12-26", "limit": 1, "published": 0, "reached": False, "files": []},
        topic_count=3,
    )
    assert captured["writer_topics"] == ["주제0"] and captured["published"] == ["제목0"], captured
    assert summary["stages"]["publisher"]["published"] == 1


def it_should_reenforce_allowance_at_publish_gate() -> None:
    """리뷰·중복 가드를 통과한 포스트가 잔여 허용량보다 많아도 발행 직전에 다시 자른다."""
    run_agent = _import_run_agent()
    if run_agent is None:
        return

    daily = {"date": "2026-12-26", "limit": 3, "published": 2, "reached": False, "files": ["a.md", "b.md"]}
    # writer 가 주제 수를 무시하고 3편을 돌려주는 경우를 가정
    summary, captured = _run_pipeline_with_stubs(run_agent, daily, topic_count=3, writer_returns=3)
    assert captured["published"] == ["제목0"], captured
    assert summary["stages"]["daily_guard"]["batch_capped"] == 2, summary["stages"]["daily_guard"]
    assert summary["stages"]["publisher"]["published"] == 1, summary["stages"]["publisher"]


def it_should_publish_full_batch_when_no_posts_yet_today() -> None:
    run_agent = _import_run_agent()
    if run_agent is None:
        return

    daily = {"date": "2026-12-26", "limit": 3, "published": 0, "reached": False, "files": []}
    summary, captured = _run_pipeline_with_stubs(run_agent, daily, topic_count=3)
    assert captured["writer_topics"] == ["주제0", "주제1", "주제2"], captured
    assert captured["published"] == ["제목0", "제목1", "제목2"], captured
    assert "capped_from" not in summary["stages"]["trend"], summary["stages"]["trend"]
    assert summary["stages"]["daily_guard"]["remaining"] == 3


def main() -> None:
    it_should_count_only_auto_posts_on_the_day()
    it_should_not_block_the_first_run_of_the_day()
    it_should_fail_open_when_directory_is_missing()
    it_should_mark_2026_12_26_live_posts_reached()
    it_should_count_remaining_allowance_and_trim_batch()
    it_should_allow_only_remaining_allowance_after_a_partial_run()
    it_should_reenforce_allowance_at_publish_gate()
    it_should_publish_full_batch_when_no_posts_yet_today()
    print("DAILY PUBLISH GUARD TESTS: PASS")


if __name__ == "__main__":
    main()
