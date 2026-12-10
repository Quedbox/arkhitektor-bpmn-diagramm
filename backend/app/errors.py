"""Public errors shared by HTTP and the generation pipeline."""


class ConnectorError(RuntimeError):
    def __init__(self, code, message, status=422, issues=None):
        self.code, self.message, self.status, self.issues = (
            code,
            message,
            status,
            issues or [],
        )
        super().__init__(code)
