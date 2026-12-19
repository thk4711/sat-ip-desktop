"""Sanitized player-adapter errors shared by playback and time shifting."""


class IPCError(Exception):
    def __init__(self, message: str, *, reason: str = "ipc_error") -> None:
        super().__init__(message)
        self.reason = reason
