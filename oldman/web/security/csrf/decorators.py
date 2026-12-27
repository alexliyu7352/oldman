# csrf/decorators.py
from functools import wraps

from oldman_server import Request

from oldman.i18n import gettext
from oldman.utils.decorators import method_adaptor
from oldman.web.authentication import authenticate_request, exempt_from_csrf
from oldman.web.exceptions import CSRFFailure


def enforce_csrf(csrf_manager, request: Request) -> None:
    """Validate one state-changing request, raising Forbidden when it fails.

    A plain function taking the manager, rather than a method on it, so that the
    decorator and the global middleware share one implementation without widening the
    manager interface that test doubles and downstream code implement.

    A request that authenticated with a credential the browser does not attach on its own
    — a bearer token, an API key header — cannot have been forged cross-site and is let
    through; one riding on a signed-in browser session never is. The caller has asked who is
    calling before this.
    """
    if exempt_from_csrf(request):
        return
    advice = gettext(
        "This page has expired, or the request could not be confirmed as coming from this site. Reload the page and try again.",
        request=request,
    )
    token = csrf_manager.get_token_from_request(request)
    if not token:
        raise CSRFFailure(gettext("CSRF token missing", request=request), page_description=advice)
    is_valid, error_msg = csrf_manager.validate_token(request, token)
    if not is_valid:
        raise CSRFFailure(
            gettext("CSRF validation failed: %(reason)s", request=request, reason=error_msg),
            page_description=advice,
        )


def _csrf_protect():
    """
    CSRF 保护装饰器

    自动从 app.ctx.csrf 获取管理器
    """

    def decorator(func):
        @wraps(func)
        async def wrapper(view, request: Request, *args, **kwargs):
            csrf_manager = request.app.ctx.csrf

            await authenticate_request(request)
            enforce_csrf(csrf_manager, request)
            if view is None:
                return await func(request, *args, **kwargs)
            return await func(view, request, *args, **kwargs)

        return wrapper

    return decorator


# 修改为装饰器工厂结构：接受配置参数，返回装饰器
def _add_csrf_token():
    """
    添加 CSRF token 到请求上下文（用于模板渲染）
    这是一个装饰器工厂，返回一个装饰器。

    使用方式:
        @app.get("/form")
        @add_csrf_token()
        async def show_form(request):
            ...
    """

    def decorator(func):
        """
        这是实际的装饰器，接收被装饰的目标函数 func。
        """

        @wraps(func)
        async def wrapper(view, request: Request, *args, **kwargs):
            """
            这是最终的包装函数，运行时被调用。
            它期望第一个参数是 view (self/None)，第二个是 request。
            """
            csrf_manager = request.app.ctx.csrf

            # 生成并附加 token
            request.ctx.csrf_token = csrf_manager.generate_token(request)
            if view is None:
                return await func(request, *args, **kwargs)
            return await func(view, request, *args, **kwargs)

        # 装饰器返回包装函数
        return wrapper

    # 工厂函数返回装饰器
    return decorator


def csrf_exempt(func):
    """CSRF-exemption decorator.

    CSRF 豁免装饰器

    只有在 `web.security.csrf.enforce` 打开、全局中间件生效时才有意义：中间件会跳过被它标记的
    handler。开关关闭时保护是逐路由声明的（`@csrf_protect`），不加保护即等于豁免，这个装饰器
    不产生任何效果。

    使用方式:
        @app.post("/webhook")
        @csrf_exempt
        async def webhook(request):
            ...
    """
    func._csrf_exempt = True
    return func


add_csrf_token = method_adaptor(_add_csrf_token)
csrf_protect = method_adaptor(_csrf_protect)
