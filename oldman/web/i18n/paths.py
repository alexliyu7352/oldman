"""Language-prefixed paths: route ``/zh-hans/items/7`` as ``/items/7``, and put the language back on addresses sent out."""

from __future__ import annotations

import re
from typing import Any

from oldman_server import Request

from oldman.i18n.utils import split_language_from_path
from oldman.logging import logger
from oldman.web.request import existing_context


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


def path_in_language(path: str, language: str | None) -> str:
    """`path` under the prefix of `language`; unchanged for the default language and while language paths are off.

    只处理站内路径：完整网址、``//`` 开头的地址，以及已经带语言前缀的路径都原样返回。
    """
    if not language:
        return path
    # Imported here: tests and the service replace the module's translation object.
    from oldman.web.i18n.translation import translation

    code = translation.resolve_language(language) if translation.use_i18n_path else ""
    if not code or code == translation.default_language or not path.startswith("/") or path.startswith("//"):
        return path
    first_segment, _ = split_language_from_path(re.split(r"[?#]", path, maxsplit=1)[0])
    if translation.resolve_language(first_segment):
        return path
    return f"/{code}{path}"


def localized_path(request: Any, path: str) -> str:
    """`path` in the language of the address the browser asked for.

    路径模式下语言只来自地址的前缀，不看 cookie：发给浏览器的站内地址不带前缀，下一页就变回默认语言。请求没有前缀时原样返回。
    """
    return path_in_language(path, getattr(existing_context(request), "detected_lang", None))


__all__ = ["localized_path", "path_in_language", "rewrite_language_prefix"]
