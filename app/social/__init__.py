"""Publishing clients for Pinterest and Bluesky, written from the vendors' public documentation."""


class PublishError(RuntimeError):
    """`may_exist`: the call that makes the post failed on the network's side, so the post may be up all the same."""

    def __init__(self, message: str, status: int | None = None, may_exist: bool = False):
        super().__init__(message)
        self.status = status
        self.may_exist = may_exist
