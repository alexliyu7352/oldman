"""Redis connections by alias, every key in the project's own namespace; native commands, locks and publish/subscribe."""

from oldman.providers.redis.client import (
    RedisAliasClient,
    RedisAliasNotConfiguredError,
    RedisClientRegistry,
    redis_client,
)
from oldman.providers.redis.keys import redis_key, redis_namespace
from oldman.providers.redis.redis import AsyncRedis

__all__ = [
    "AsyncRedis",
    "RedisAliasClient",
    "RedisAliasNotConfiguredError",
    "RedisClientRegistry",
    "redis_client",
    "redis_key",
    "redis_namespace",
]
