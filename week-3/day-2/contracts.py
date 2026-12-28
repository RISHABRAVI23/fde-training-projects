from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str
    limit: int = 5
    sort: Literal["relevance", "newest"] = "relevance"


def explain_errors(e: ValidationError, allowed: list[str]) -> str:
    """One line per problem, written for the caller to act on."""
    errors = e.errors()
    explanation = ""
    for i, error in enumerate(errors):
        error_type = error["type"]
        loc = error["loc"]
        msg = error["msg"]
        model_input = error["input"]

        explanation += (
            f"Error number: {i + 1}\n"
            + f"Error type: {error_type}\n"
            + f"Error message: {'.'.join(str(item) for item in loc)} : {msg}. {f'Allowed fields: {', '.join(allowed)} ' if error_type == 'extra_forbidden' else ''}\n"
            + f"Model's input: {model_input}\n\n"
        )

    return explanation


if __name__ == "__main__":
    A = {"query": "backup"}
    B = {"query": "backup", "limit": "10"}
    C = {"query": "backup", "limt": 10}  # note the spelling
    D = {"query": "backup", "sort": "oldest"}
    E = {"query": None}

    queries = [A, B, C, D, E]

    for query in queries:
        try:
            print(SearchArgs.model_validate(query))
            print("\n")
        except ValidationError as e:
            print(f"Validation error in query:{query}\n")
            print(explain_errors(e, list(SearchArgs.model_fields)))
            print("\n")

    F = {"qurey": "backup", "limit": "ten"}

    try:
        print(SearchArgs.model_validate(F))
        print("\n")
    except ValidationError as e:
        print(f"ValidationError in F: {F}")
        print(explain_errors(e, list(SearchArgs.model_fields)))
        print("\n")
