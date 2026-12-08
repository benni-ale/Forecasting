#!/usr/bin/env python3
"""Delete articles older than RETENTION_DAYS (default 30).

Intended to run as a scheduled job (e.g. Heroku Scheduler: `python prune_old_news.py`)
to keep the rolling window of news bounded and the database under its storage limit.

Connection:
  - Uses DATABASE_URL (Heroku) when present, otherwise the local DB_* env vars.
"""
import os
import logging

from dotenv import load_dotenv
from news_collector import DatabaseManager
from job_logging import finish_execution, start_execution

load_dotenv()

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("prune_old_news")


def _dsn():
    dsn = os.getenv("DATABASE_URL")
    if dsn and dsn.startswith("postgres://"):
        dsn = dsn.replace("postgres://", "postgresql://", 1)
    return dsn


def prune_unscored(cur, days):
    """Delete articles_unscored rows collected more than `days` ago (never scored).

    Keeps the 1 GB Postgres plan safe: full_text makes these rows ~4 KB each.
    Returns the number of deleted rows (0 if the table doesn't exist yet).
    """
    cur.execute("SELECT to_regclass('articles_unscored') IS NOT NULL")
    if not cur.fetchone()[0]:
        return 0
    cur.execute(
        "DELETE FROM articles_unscored WHERE created_at < (now() - make_interval(days => %s))",
        (days,),
    )
    return cur.rowcount


def main():
    days = int(os.getenv("RETENTION_DAYS", "30"))
    unscored_days = int(os.getenv("UNSCORED_RETENTION_DAYS", "30"))
    trigger = os.getenv("JOB_TRIGGER_SOURCE", "scheduler")
    exec_id = start_execution(
        "prune_old_news",
        trigger,
        extra_metrics={"retention_days": days},
    )
    deleted = 0
    try:
        dsn = _dsn()
        db = DatabaseManager(dsn=dsn) if dsn else DatabaseManager()

        with db:
            cur = db.conn.cursor()
            try:
                cur.execute(
                    "DELETE FROM articles WHERE time_published < (now() - make_interval(days => %s))",
                    (days,),
                )
                deleted = cur.rowcount
                deleted_unscored = prune_unscored(cur, unscored_days)
                db.conn.commit()
                logger.info("Pruned %s articles older than %s days, %s unscored older than %s days",
                            deleted, days, deleted_unscored, unscored_days)
            except Exception:
                db.conn.rollback()
                logger.exception("Prune failed; rolled back")
                raise
            finally:
                cur.close()

        finish_execution(
            exec_id,
            "completed",
            articles_found=deleted,
            summary_message=(f"Deleted {deleted} articles older than {days} days, "
                             f"{deleted_unscored} unscored older than {unscored_days} days"),
            extra_metrics={"retention_days": days, "articles_deleted": deleted,
                           "unscored_retention_days": unscored_days, "unscored_deleted": deleted_unscored},
        )
    except Exception as e:
        finish_execution(
            exec_id,
            "error",
            error_message=str(e),
            summary_message=f"Prune failed: {e}",
            extra_metrics={"retention_days": days, "articles_deleted": deleted},
        )
        raise


if __name__ == "__main__":
    main()
