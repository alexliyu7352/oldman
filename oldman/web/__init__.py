"""What oldman adds to the server for applications: class views, route registration, the action protocol, templates.

服务器自己的名字（OldmanServer、Request、json、redirect、NotFound……）直接从 oldman_server 导入，这里不再转出。
"""

from oldman.web.http import HTTPMethodView
from oldman.web.request import get_arg, request_accepts_json
from oldman.web.response import api_response, replace_html_response
from oldman.web.routing import Router, autodiscover, import_app_modules, router
from oldman.web.template import render_template

__all__ = [
    "HTTPMethodView",
    "Router",
    "api_response",
    "autodiscover",
    "get_arg",
    "import_app_modules",
    "render_template",
    "replace_html_response",
    "request_accepts_json",
    "router",
]
