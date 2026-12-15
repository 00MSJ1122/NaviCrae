class HubError(Exception):
    def __init__(self, code: str, status: int = 400, **safe_details):
        super().__init__(code)
        self.code = code
        self.status = status
        self.details = safe_details
