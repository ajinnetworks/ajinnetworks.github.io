"""
run_agent.py — 블로그 자동화 에이전트 메인 진입점
Goal → Work → Result 3-tier 오케스트레이션

사용법:
  python scripts/run_agent.py --mode once                          # GitHub Pages 즉시 발행
  python scripts/run_agent.py --mode dry-run                       # 발행 없이 초안만
  python scripts/run_agent.py --mode trend-only                    # 트렌드 수집만
  python scripts/run_agent.py --mode write-only --topic "AI 자동화" # 특정 주제 초안
  python scripts/run_agent.py --mode init-repo                     # GitHub 레포 초기화
  python scripts/run_agent.py --mode once --platform wordpress      # WordPress 발행
"""

import argparse
import io
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

if sys.stdout.encoding != 'utf-8':
    sys.stdout = io.TextIOWrapper(
        sys.stdout.buffer, encoding='utf-8', errors='replace'
    )
if sys.stderr.encoding != 'utf-8':
    sys.stderr = io.TextIOWrapper(
        sys.stderr.buffer, encoding='utf-8', errors='replace'
    )

from dotenv import load_dotenv

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from agents.gemini_client import GeminiGenerationError
from agents.trend_agent import run_trend_agent
from agents.writer_agent import run_writer_agent
from agents.reviewer_agent import run_reviewer_agent
from agents.publisher_agent import run_publisher_agent
from agents.github_publisher import run_github_publisher, init_github_repo, get_github_config
from agents.body_duplicate_guard import apply_body_duplicate_guard
from agents.title_duplicate_guard import apply_title_duplicate_guard
from agents.daily_publish_guard import (
    check_daily_limit,
    limit_batch_to_allowance,
    remaining_daily_allowance,
)

load_dotenv(ROOT / ".env", override=False)

log_level = os.environ.get("LOG_LEVEL", "INFO")
_log_dir = ROOT / "output" / "logs"
_log_dir.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=getattr(logging, log_level),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(
            _log_dir / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log",
            encoding="utf-8",
        ),
    ],
)
logger = logging.getLogger("run_agent")


def validate_env(platform: str = "github") -> bool:
    required = ["GEMINI_API_KEY"]  # GEMINI_MODELS는 선택: 없으면 실행 시 API에서 탐색
    if platform == "github":
        required += ["BLOG_REPO"]
    elif platform == "wordpress":
        required += ["WORDPRESS_URL", "WORDPRESS_USERNAME", "WORDPRESS_APP_PASSWORD"]

    missing = [k for k in required if not os.environ.get(k, "").strip()]
    if platform == "github" and not any(
        os.environ.get(k, "").strip() for k in ("BLOG_GITHUB_TOKEN", "GITHUB_TOKEN")
    ):
        missing.append("BLOG_GITHUB_TOKEN or GITHUB_TOKEN")
    if missing:
        logger.error(f"필수 환경변수 미설정: {missing}")
        logger.error("config/.env.sample 참고 후 .env에 입력하세요.")
        return False
    return True


def run_full_pipeline(
    dry_run: bool = False,
    topic_override: str = None,
    platform: str = "github",
) -> dict:
    start_time = datetime.now()
    platform_label = {"github": "GitHub Pages", "wordpress": "WordPress"}.get(platform, platform)

    logger.info("=" * 60)
    logger.info(f"Blog Agent 시작: {start_time.strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info(f"플랫폼: {platform_label} | 모드: {'DRY-RUN' if dry_run else '실제 발행'}")
    logger.info("=" * 60)

    result_summary = {"run_at": start_time.isoformat(), "platform": platform, "dry_run": dry_run, "stages": {}}

    def finish(summary: dict) -> dict:
        summary["elapsed_seconds"] = round((datetime.now() - start_time).total_seconds(), 1)
        summary_path = _log_dir / f"summary_{start_time.strftime('%Y%m%d_%H%M%S')}.json"
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary

    # STAGE 0: 하루 발행 상한 (KST) — 지연 실행된 schedule·중복 workflow_dispatch 방지
    # 상한에 닿지 않았어도 남은 허용량(limit - published)이 이번 실행의 최대 발행 수다.
    daily = None
    if not dry_run:
        daily = check_daily_limit()
        daily["remaining"] = remaining_daily_allowance(daily)
        result_summary["stages"]["daily_guard"] = daily
        if daily["reached"]:
            logger.info(
                "[DAILY-GUARD] 오늘(%s KST) 자동 발행 %s편 ≥ 상한 %s편 → 추가 발행 없이 정상 종료",
                daily["date"], daily["published"], daily["limit"],
            )
            result_summary["skipped"] = {"reason": "daily_limit"}
            return finish(result_summary)
        logger.info(
            "[DAILY-GUARD] 오늘(%s KST) 자동 발행 %s/%s편 → 남은 허용량 %s편만 진행",
            daily["date"], daily["published"], daily["limit"], daily["remaining"],
        )

    # STAGE 1: 트렌드 수집
    logger.info("\n[STAGE 1] 트렌드 수집 & 주제 선정")
    if topic_override:
        topics = [{"keyword": topic_override, "angle": f"{topic_override} 실용 분석", "reason": "수동 지정", "estimated_search_volume": "unknown"}]
    else:
        topics = run_trend_agent()
    # 선정 주제도 잔여 허용량을 넘지 않게 자른다 (남는 주제는 글 생성·API 호출 자체를 줄임)
    topics, trimmed = limit_batch_to_allowance(topics, daily)
    if trimmed:
        logger.info(
            "[DAILY-GUARD] 오늘 잔여 허용량 %s편(%s/%s) → 선정 주제 %s개 중 %s개만 진행",
            daily["remaining"], daily["published"], daily["limit"],
            len(topics) + trimmed, len(topics),
        )
    result_summary["stages"]["trend"] = {"count": len(topics), "topics": [t["keyword"] for t in topics]}
    if trimmed:
        result_summary["stages"]["trend"]["capped_from"] = len(topics) + trimmed
    logger.info(f"선정 주제: {[t['keyword'] for t in topics]}")
    if not topics:
        if daily is not None and daily.get("remaining") == 0:
            result_summary["skipped"] = {"reason": "daily_limit"}
            return finish(result_summary)
        logger.warning("최근 글과 겹치지 않는 새 주제가 없어 추가 발행 없이 정상 종료합니다")
        result_summary["skipped"] = {"reason": "no_fresh_topic"}
        return finish(result_summary)

    # STAGE 2: 작성
    logger.info("\n[STAGE 2] 포스트 작성")
    posts = run_writer_agent(topics)
    result_summary["stages"]["writer"] = {"attempted": len(topics), "succeeded": sum(1 for p in posts if not p.get("error"))}

    # STAGE 3: 검수
    logger.info("\n[STAGE 3] 품질 검수")
    reviewed_posts = run_reviewer_agent(posts)
    passed = [p for p in reviewed_posts if p.get("review_result", {}).get("pass")]
    result_summary["stages"]["reviewer"] = {
        "total": len(reviewed_posts),
        "passed": len(passed),
        "scores": [p.get("review_result", {}).get("total_score") for p in reviewed_posts],
    }

    # STAGE 3.5: 본문 중복 검사 (최근 게시글 + 같은 회차) — 발행 전 마지막 관문
    # 검수 합격분만 대상으로 한다. 같은 회차의 미합격 초안은 발행되지 않으므로
    # 비교 기준(reference)에 넣지 않아, 정상 글이 초안과 겹쳐 차단되는 일을 피한다.
    logger.info("\n[STAGE 3.5] 본문 중복 검사 (최근 게시글·같은 회차)")
    ready_posts = [p for p in reviewed_posts if p.get("review_result", {}).get("pass")]
    ready_posts, _body_blocked, body_summary = apply_body_duplicate_guard(ready_posts)
    result_summary["stages"]["body_guard"] = body_summary
    logger.info(
        "[BODY-GUARD] 통과=%s 보류=%s 이력=%s편(loaded=%s) 임계값=%s",
        body_summary["kept"], body_summary["blocked"], body_summary["history_posts"],
        body_summary["history_loaded"], body_summary["threshold"],
    )
    if not ready_posts:
        raise RuntimeError(
            "본문 중복 검사 후 발행 가능한 포스트가 0개입니다. "
            "차단된 글과 매칭된 기존 글은 body_guard 로그를 확인하세요."
        )

    # STAGE 3.6: 제목·주제 중복 검사 (전체 기존 글 + 같은 회차) — 발행 전 마지막 관문
    logger.info("\n[STAGE 3.6] 제목·주제 중복 검사 (전체 기존 글·같은 회차)")
    ready_posts, _title_blocked, title_summary = apply_title_duplicate_guard(ready_posts)
    result_summary["stages"]["title_guard"] = title_summary
    logger.info(
        "[TITLE-GUARD] 통과=%s 보류=%s 이력=%s편(loaded=%s) 최근=%s편",
        title_summary["kept"], title_summary["blocked"], title_summary["history_posts"],
        title_summary["history_loaded"], title_summary["recent_posts"],
    )
    if not ready_posts:
        raise RuntimeError(
            "제목·주제 중복 검사 후 발행 가능한 포스트가 0개입니다. "
            "차단된 글과 매칭된 기존 글은 body_guard·title_guard 로그를 확인하세요."
        )

    # 발행 직전 마지막 관문: 남은 하루 허용량만큼만 발행한다 (리뷰·중복 가드 이후에도 재확인)
    ready_posts, trimmed = limit_batch_to_allowance(ready_posts, daily)
    if trimmed:
        logger.info(
            "[DAILY-GUARD] 오늘 잔여 허용량 %s편 → 발행 배치 %s개 중 %s개로 제한",
            daily["remaining"], len(ready_posts) + trimmed, len(ready_posts),
        )
        result_summary["stages"]["daily_guard"]["batch_capped"] = trimmed
    if not ready_posts:
        logger.info("[DAILY-GUARD] 오늘 잔여 허용량이 없어 발행 없이 정상 종료")
        result_summary["skipped"] = {"reason": "daily_limit"}
        return finish(result_summary)

    # STAGE 4: 발행 (dry_run=True 이면 github_publisher 내부에서 커밋 차단)
    logger.info(f"\n[STAGE 4] 발행 → {platform_label}" + (" [DRY-RUN]" if dry_run else ""))
    if platform == "github":
        publish_results = run_github_publisher(ready_posts, dry_run=dry_run)
        result_summary["stages"]["publisher"] = {
            "platform": "github_pages",
            "dry_run": dry_run,
            "published": sum(r.get("action") == "일괄 커밋" for r in publish_results),
            "dry_run_ready": sum(r.get("action") == "dry-run" for r in publish_results),
            "duplicates_skipped": sum(r.get("action") == "duplicate_skipped" for r in publish_results),
            "failed": len([r for r in publish_results if r.get("error")]),
            "commit_urls": [r.get("commit_url") for r in publish_results if r.get("commit_url") and r.get("commit_url") != "(dry-run)"],
            "blog_url": next((r.get("blog_url") for r in publish_results if r.get("blog_url") and r.get("blog_url") != "(dry-run)"), None),
        }
    else:
        publish_results = run_publisher_agent(ready_posts)
        result_summary["stages"]["publisher"] = {
            "platform": platform,
            "dry_run": dry_run,
            "published": len([r for r in publish_results if not r.get("error")]),
            "urls": [r.get("url") for r in publish_results if r.get("url")],
        }

    elapsed = (datetime.now() - start_time).total_seconds()
    result_summary["elapsed_seconds"] = round(elapsed, 1)
    summary_path = _log_dir / f"summary_{start_time.strftime('%Y%m%d_%H%M%S')}.json"
    summary_path.write_text(json.dumps(result_summary, ensure_ascii=False, indent=2), encoding="utf-8")

    logger.info("\n" + "=" * 60)
    logger.info(f"  플랫폼: {platform_label}")
    logger.info(f"  주제: {result_summary['stages']['trend']['count']}개")
    logger.info(f"  작성: {result_summary['stages']['writer']['succeeded']}개")
    logger.info(f"  합격: {result_summary['stages']['reviewer']['passed']}개")
    logger.info(f"  본문 중복 보류: {result_summary['stages']['body_guard']['blocked']}개")
    logger.info(f"  제목 중복 보류: {result_summary['stages']['title_guard']['blocked']}개")
    pub = result_summary["stages"].get("publisher", {})
    label = "[DRY-RUN] 커밋 차단" if dry_run else "발행"
    count = pub.get("dry_run_ready", 0) if dry_run else pub.get("published", 0)
    logger.info(f"  {label}: {count}개")
    if pub.get("blog_url"):
        logger.info(f"  URL : {pub['blog_url']}")
    logger.info(f"  시간: {elapsed:.1f}초")
    logger.info("=" * 60)
    return result_summary


def main():
    parser = argparse.ArgumentParser(description="Blog Auto-Agent")
    parser.add_argument("--mode", choices=["once", "dry-run", "trend-only", "write-only", "init-repo"], default="dry-run")
    parser.add_argument("--platform", choices=["github", "wordpress", "tistory"], default="github")
    parser.add_argument("--topic", type=str, default=None)
    args = parser.parse_args()

    for d in ["output/drafts", "output/published", "output/logs"]:
        (ROOT / d).mkdir(parents=True, exist_ok=True)

    if args.mode == "init-repo":
        load_dotenv(ROOT / ".env", override=False)
        try:
            cfg = get_github_config()
            logger.info(f"GitHub 레포 초기화: {cfg['repo_name']}")
            success = init_github_repo(cfg, dry_run=False)
            if success:
                username = cfg["repo_name"].split("/")[0]
                print(f"\n✅ 초기화 완료: https://github.com/{cfg['repo_name']}")
                print(f"   블로그 URL : https://{username}.github.io")
            else:
                print("❌ 초기화 실패 — 로그 확인")
        except EnvironmentError as e:
            logger.error(str(e))
            sys.exit(1)
        return

    if not validate_env(args.platform):
        sys.exit(1)

    if args.mode == "trend-only":
        topics = run_trend_agent()
        print(json.dumps(topics, ensure_ascii=False, indent=2))
    elif args.mode == "write-only":
        if not args.topic:
            logger.error("--topic 필요. 예: --topic 'AI 물류 자동화'")
            sys.exit(1)
        run_full_pipeline(dry_run=True, topic_override=args.topic, platform=args.platform)
    elif args.mode == "dry-run":
        run_full_pipeline(dry_run=True, platform=args.platform)
    elif args.mode == "once":
        summary = run_full_pipeline(dry_run=False, platform=args.platform)
        if summary.get("skipped"):
            # 하루 상한 도달·새 주제 없음: 추가 발행 없이 정상 종료 (no-op success)
            logger.info("발행 건너뜀: %s", summary["skipped"].get("reason"))
            return
        if args.platform == "github":
            publisher = summary["stages"]["publisher"]
            if publisher["failed"] or not (publisher["published"] or publisher["duplicates_skipped"]):
                logger.error("PUBLISH_INCOMPLETE")
                sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except GeminiGenerationError as error:
        logger.error("SAFE_STOP_GEMINI: %s", error)
        sys.exit(1)
