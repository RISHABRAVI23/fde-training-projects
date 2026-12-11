"""Values the seed script and the load test must agree on."""

USER_COUNT = 20
NOTES_PER_USER = 50
# A made-up password for throwaway accounts on your own machine.
PASSWORD = "load-test-only-password"
# Words put into notes, so searches have something to find.
WORDS = ["meeting", "budget", "recipe", "travel", "project", "garden", "invoice"]


def email_for(number: int) -> str:
    return f"load{number}@example.com"


def username_for(number: int) -> str:
    return f"load_user_{number}"
