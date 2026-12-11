"""Sanitized player-adapter errors shared by playback and time shifting."""


class IPCError(Exception):
    def __init__(self, message, *, reason="ipc_error"):
        super().__init__(message)
        self.reason = reason
