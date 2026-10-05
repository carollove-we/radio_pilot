class WebError(Exception):
    def __init__(self, code, message, status=422, **details):
        self.code, self.message, self.status, self.details = (
            code,
            message,
            status,
            details,
        )
        super().__init__(message)

    def payload(self):
        return {
            "code": self.code,
            "message": self.message,
            "artifact_id": self.details.get("artifact_id"),
            "block_id": self.details.get("block_id"),
            "details": self.details,
        }
