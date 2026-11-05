from fastapi.responses import JSONResponse


class APIError(Exception):
    def __init__(self, status: int, code: int, message: str, *, headers=None):
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}
        super().__init__(message)


def error_response(error: APIError, trace_id: str):
    return JSONResponse({"code": error.code, "message": error.message,
                         "data": {"trace_id": trace_id}}, status_code=error.status,
                        headers=error.headers)
