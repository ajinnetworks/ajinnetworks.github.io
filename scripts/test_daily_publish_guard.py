"""하루 발행 상한 가드(daily_publish_guard) 회귀 테스트.

실행: python3 scripts/test_daily_publish_guard.py
      (site-integrity 워크플로에서 실행. 표준 라이브러리만 사용)

지연 실행된 schedule cron 과 수동 workflow_dispatch 가 같은 날 겹쳐 하루 6편을
발행하던 문제(2026-12-17·19·22·24)를 막는지 확인한다.
"""

import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from agents.daily_publish_guard import (  # noqa: E402
    AUTO_AUTHOR,
    check_daily_limit,
    published_auto_posts_on,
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


def main() -> None:
    it_should_count_only_auto_posts_on_the_day()
    it_should_not_block_the_first_run_of_the_day()
    it_should_fail_open_when_directory_is_missing()
    it_should_mark_2026_12_26_live_posts_reached()
    print("DAILY PUBLISH GUARD TESTS: PASS")


if __name__ == "__main__":
    main()
