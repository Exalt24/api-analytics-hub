"""Publishing clients for Pinterest and Bluesky, written from the vendors' public documentation."""


class PublishError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status
