"""The framework's root package: `bootstrap_service` prepares settings, Apps and models outside a running service.

@author:alex
@date:2023/12/29
@time:上午1:23
"""

__author__ = "alex"

from oldman.runtime.bootstrap import (
    ServiceBootstrapContext,
    bootstrap_service,
)

__all__ = ["ServiceBootstrapContext", "bootstrap_service"]
