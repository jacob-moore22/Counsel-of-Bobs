"""What can go wrong with a model, in the words the engine acts on."""


class CardError(Exception):
    """Something broke; the message says what."""


class ModelOff(CardError):
    """The model server or machine isn't answering. The job can move or wait."""


class Busy(CardError):
    """It's there, but someone else is using it. Try again soon."""


class Quota(CardError):
    """Out of usage or credits for now. Another card with the same role should take over."""


class Stopped(CardError):
    """The owner stopped this job."""


class Result:
    """How a step ended. state: DONE, BLOCKED (needs an answer), LATER (try again, maybe elsewhere),
    QUOTA (this card is out of usage), STOPPED or ERROR."""

    def __init__(self, state, text=""):
        self.state, self.text = state, text

    def __repr__(self):
        return f"Result({self.state}, {self.text[:60]!r})"
