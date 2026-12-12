from pydantic import BaseModel, Field
from reccy.checks import Outcome, Report, Result

MAX_CALLBACK_STATUSES = 64


class AudioDiagnostics(BaseModel):
    callback_statuses: list[str] = Field(default_factory=list)
    callback_status_count: int = 0
    callback_errors: list[str] = Field(default_factory=list)
    stream_errors: list[str] = Field(default_factory=list)

    def record_callback_status(self, status: str) -> None:
        self.callback_status_count += 1
        self.callback_statuses.append(status)
        del self.callback_statuses[:-MAX_CALLBACK_STATUSES]

    def record_callback_error(self, error: str) -> None:
        self.callback_errors.append(error)

    def record_stream_error(self, error: str) -> None:
        self.stream_errors.append(error)

    def playback_report(self) -> Report:
        """Inspect pending callback errors without consuming UI notifications."""
        errors = self.callback_errors.copy()
        return Report(
            required=['callback'],
            results=[
                Result(
                    key='callback',
                    outcome=Outcome.failed if errors else Outcome.passed,
                    detail='; '.join(errors) or 'No callback errors',
                ),
                Result(
                    key='status',
                    outcome=Outcome.failed
                    if self.callback_status_count
                    else Outcome.passed,
                    detail=f'{self.callback_status_count} callback status messages',
                ),
            ],
        )

    def take_errors(self) -> list[str]:
        errors: list[str] = []
        while self.stream_errors:
            errors.append(self.stream_errors.pop(0))
        while self.callback_errors:
            errors.append(self.callback_errors.pop(0))
        return errors
