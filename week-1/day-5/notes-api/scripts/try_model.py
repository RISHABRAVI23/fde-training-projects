"""Ask the configured model one question. With MODEL_PROVIDER=claude THIS COSTS MONEY.

    python -m scripts.try_model "What is a token?"

For checking a new key or model by hand. No test and no CI job runs it.
"""

import asyncio
import logging
import sys

from notes_api.deps import close_model_client, get_model_client
from notes_api.errors import APIError
from notes_api.model_client import ModelError


async def main(question: str) -> int:
    try:
        client = get_model_client()
        async for event in client.stream(question):
            if event.type == "text_delta":
                print(event.text, end="", flush=True)
            else:
                print(f"\n[{event.model_dump_json()}]")
    except APIError:
        print("No model is set up. See 'The assistant' in README.md.")
        return 1
    except ModelError as error:
        print(f"\nfailed: {error.code}: {error.message}")
        return 1
    finally:
        await close_model_client()
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    logging.getLogger("notes_api.model").setLevel(logging.INFO)
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "Say hello.")))
