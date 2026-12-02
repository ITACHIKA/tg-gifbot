class UserError(Exception):
    """A safe, actionable message that can be sent to the user."""


class ProcessFailure(Exception):
    def __init__(self, label: str, stderr: str = ""):
        super().__init__(f"{label} failed")
        self.stderr = stderr
