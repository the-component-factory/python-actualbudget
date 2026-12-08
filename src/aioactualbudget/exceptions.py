"""Asynchronous Python client for Actual Budget."""


class ActualBudgetError(Exception):
    """Generic exception."""


class ActualBudgetConnectionError(ActualBudgetError):
    """The Actual server cannot be reached."""


class ActualBudgetAuthenticationError(ActualBudgetError):
    """The Actual server rejected the API key."""


class ActualBudgetNotFoundError(ActualBudgetError):
    """The budget file does not exist or the API key has no access to it."""


class ActualBudgetEncryptionError(ActualBudgetError):
    """The encryption password of the budget is missing or wrong."""


class ActualBudgetResetError(ActualBudgetError):
    """The budget file was reset on the server.

    Download the budget again to continue.
    """
