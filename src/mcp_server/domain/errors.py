"""Domain errors. The interface layer maps these to MCP tool errors."""


class DomainError(Exception):
    """Base for errors the caller can act on."""


class ProductNotFound(DomainError):
    def __init__(self, sku: str):
        super().__init__(f"No product with SKU '{sku}'.")
        self.sku = sku


class DownstreamUnavailable(Exception):
    """The data source timed out, failed, or its circuit is open. Retryable by the caller."""


class QuotaExceeded(DomainError):
    """The daily downstream call budget is used up."""

    def __init__(self):
        super().__init__("Daily catalog capacity has been reached. Try again after 00:00 UTC.")


class KeyNotFound(DomainError):
    def __init__(self, key: str):
        super().__init__(f"No key '{key}'. Use redis_scan_keys to find existing keys.")


class WrongKeyType(DomainError):
    TOOL_FOR_TYPE = {"string": "redis_get", "hash": "redis_hgetall", "list": "redis_lrange",
                     "stream": "redis_xrange"}

    def __init__(self, key: str, actual: str):
        tool = self.TOOL_FOR_TYPE.get(actual)
        hint = f"Use {tool} instead." if tool else f"There is no tool for {actual} values yet; redis_key_info shows its size and TTL."
        super().__init__(f"Key '{key}' holds a {actual}. {hint}")


class KeyOutsidePrefix(DomainError):
    def __init__(self, what: str, prefix: str):
        super().__init__(f"{what} must start with the prefix '{prefix}'; this server only reads keys under it.")


class WriteNotAllowed(DomainError):
    """The key is outside the write allow-list, or the change is too large."""


class ConfirmationInvalid(DomainError):
    """The confirmation is missing its preview, expired, for another change, or the value moved."""
