#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双拼拍卖播报机器人 —— 启动入口。"""
from __future__ import annotations

import asyncio
import logging
import logging.handlers
import re
import sys

from telegram import BotCommand, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from spb import cmd, config, msg, panels
from spb.db import DB
from spb.fragment import Fragment
from spb.jobs import Jobs
from spb.notify import Broadcaster
from spb.scanner import Scanner
from spb.runtime import InstanceLock
from spb.pinyin import asset_summary


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        result = super().format(record)
        if config.BOT_TOKEN:
            result = result.replace(config.BOT_TOKEN, "[BOT_TOKEN]")
        return re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot[REDACTED]", result)


def setup_logging() -> None:
    config.ensure_runtime_dirs()
    fmt = RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(
        config.LOGS / "bot.log", maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)
    for name in ("httpx", "httpcore", "asyncio"):
        logging.getLogger(name).setLevel(logging.WARNING)


async def post_init(application: Application) -> None:
    db: DB = application.bot_data["db"]
    frag: Fragment = application.bot_data["frag"]
    scanner: Scanner = application.bot_data["scanner"]
    broadcaster: Broadcaster = application.bot_data["broadcaster"]
    try:
        await frag.start()
    except Exception as e:  # 网络失败也先跑起来，任务里会重试
        logging.getLogger("boot").warning("fragment warmup failed: %s", e)
    jobs = Jobs(application, db, scanner, broadcaster)
    application.bot_data["jobs"] = jobs
    tasks = application.bot_data.setdefault("background_tasks", set())
    for name, coro in (("broadcaster", broadcaster.loop()), ("jobs", jobs.run())):
        task = asyncio.create_task(coro, name=name)
        tasks.add(task)
        task.add_done_callback(lambda done: _background_done(application, done))
    try:
        await application.bot.set_my_commands([
            BotCommand("start", "开始"),
            BotCommand("help", "帮助"),
            BotCommand("admin", "管理员"),
        ])
    except Exception as exc:
        logging.getLogger("boot").warning("register commands failed: %s", exc)


def _background_done(application: Application, task: asyncio.Task) -> None:
    application.bot_data.get("background_tasks", set()).discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    logging.getLogger("main").critical(
        "background task %s exited unexpectedly", task.get_name(),
        exc_info=(type(exc), exc, exc.__traceback__) if exc else None)
    application.bot_data["background_error"] = exc or RuntimeError("background worker stopped")
    application.stop_running()


async def post_stop(application: Application) -> None:
    # PTB waits for Application.create_task() in stop(). Infinite workers must
    # be owned here, or shutdown waits forever before post_shutdown can run.
    tasks = list(application.bot_data.get("background_tasks", set()))
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    application.bot_data.get("background_tasks", set()).clear()


async def post_shutdown(application: Application) -> None:
    await post_stop(application)
    frag: Fragment = application.bot_data.get("frag")
    if frag:
        await frag.close()
    db = application.bot_data.get("db")
    if db:
        db.close()


async def on_error(update, context) -> None:
    error = context.error
    log = logging.getLogger("handlers")
    log.error("update handler failed", exc_info=(type(error), error, error.__traceback__))
    # 尽力给用户一个明确回应，避免按钮点了没反应；通知失败只记调试日志。
    try:
        query = getattr(update, "callback_query", None) if isinstance(update, Update) else None
        message = getattr(update, "message", None) if isinstance(update, Update) else None
        if query is not None:
            await query.answer("⚠️ 开小差了，请再点一次", show_alert=True)
        elif message is not None:
            await message.reply_text("⚠️ 系统开小差了，请重试")
    except Exception:
        log.debug("failed to notify user about handler error", exc_info=True)


def main() -> None:
    setup_logging()
    log = logging.getLogger("main")
    try:
        config.validate_environment()
    except ValueError as exc:
        log.error("%s", exc)
        sys.exit(1)

    # The shared input state machine and synchronous SQLite connection have one
    # update owner; network scanning/delivery remains asynchronous.
    with InstanceLock(config.DATA_DIR / "bot.lock"):
        run_bot(log)


def run_bot(log) -> None:
    db = DB()
    try:
        summary = asset_summary()
        log.info("local assets verified: %s", summary)
        app = build_application(db)
        log.info("bot starting version=%s admin=%s", config.VERSION, config.ADMIN_ID)
        app.run_polling(drop_pending_updates=False, allowed_updates=["message", "callback_query"])
        if app.bot_data.get("background_error"):
            raise RuntimeError("background worker failed; see logs") from app.bot_data["background_error"]
    finally:
        db.close()


def build_application(db: DB) -> Application:
    app = Application.builder().token(config.BOT_TOKEN).concurrent_updates(False).build()
    frag = Fragment(concurrency=int(db.settings().get("preload_concurrency") or 16), request_interval=0.2)
    scanner = Scanner(db, frag)
    broadcaster = Broadcaster(app, db)
    broadcaster.enricher = scanner.enrich_event

    app.bot_data.update(
        db=db, frag=frag, scanner=scanner, broadcaster=broadcaster,
        admin_id=config.ADMIN_ID,
    )

    app.add_handler(CommandHandler("start", cmd.cmd_start))
    app.add_handler(CommandHandler("help", cmd.cmd_help))
    app.add_handler(CommandHandler("admin", cmd.cmd_admin))
    app.add_handler(CallbackQueryHandler(panels.on_callback))
    app.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & (filters.TEXT | filters.FORWARDED) & ~filters.COMMAND, msg.on_private_text))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.PHOTO, msg.on_private_photo))

    app.post_init = post_init
    app.post_stop = post_stop
    app.post_shutdown = post_shutdown
    app.add_error_handler(on_error)

    return app


if __name__ == "__main__":
    main()
