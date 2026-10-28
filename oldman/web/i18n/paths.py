"""Language-prefixed paths: route ``/zh-hans/items/7`` as ``/items/7`` and remember the language."""

from __future__ import annotations

from oldman_server import Request

from oldman.i18n.utils import split_language_from_path
from oldman.logging import logger


def rewrite_language_prefix(request: Request) -> str | None:
    """Return the path without a configured language prefix, recording the language on the request.

    ``i18n.use_i18n_path`` 打开时由 ``WebApplication`` 以 ``app.rewrite_path`` 安装，在路由与所有中间件之前对每个请求执行一次。
    认出语言时：``request.ctx.detected_lang`` 是语言，``clean_path`` 是去掉前缀的路径，``original_path`` 是原路径，请求按去掉前缀的路径路由
    （查询串保留，``request.raw_url`` 仍是客户端发来的原样）。第一段不是已配置的语言时三项都是 None，请求按原路径路由。
    """
    # Imported here: tests and the service replace the module's translation object.
    from oldman.web.i18n.translation import translation

    ctx = request.ctx
    ctx.detected_lang = None
    ctx.clean_path = None
    ctx.original_path = None

    prefix, clean_path = split_language_from_path(request.path)
    detected_language = translation.resolve_language(prefix)
    if not detected_language:
        return None

    ctx.original_path = request.path
    ctx.detected_lang = detected_language
    ctx.clean_path = clean_path
    logger.debug("i18n path rewrite: %s -> %s", ctx.original_path, clean_path)
    return clean_path


__all__ = ["rewrite_language_prefix"]
