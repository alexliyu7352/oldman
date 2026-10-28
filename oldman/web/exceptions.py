"""The web exception oldman adds; the HTTP exceptions themselves are the server's (oldman_server.exceptions)."""

from oldman_server.exceptions import Forbidden


class CSRFFailure(Forbidden):
    """A state-changing request whose CSRF token or origin did not check out.

    Still a 403, so code that handles Forbidden keeps working. The HTML error page shows
    `page_description` — what the visitor can do about it, already translated — instead of
    claiming they lack permission; the message itself stays for logs and JSON responses.
    """

    def __init__(self, message: str, *, page_description: str) -> None:
        super().__init__(message)
        self.page_description = page_description


__all__ = ["CSRFFailure"]
