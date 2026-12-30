import tiktoken

ENGLISH = (
    "The team met on Monday and chose PostgreSQL for the Notes app. "
    "They chose it because it supports full-text search. "
    "Asha will write the database migration by Friday. "
    "The hosting budget is 500 dollars per month."
)

HINDI = (
    "टीम सोमवार को मिली और नोट्स ऐप के लिए PostgreSQL चुना। "
    "उन्होंने इसे इसलिए चुना क्योंकि यह फुल-टेक्स्ट सर्च को सपोर्ट करता है। "
    "आशा शुक्रवार तक डेटाबेस माइग्रेशन लिखेंगी। "
    "होस्टिंग का बजट 500 डॉलर प्रति माह है।"
)

PYTHON_CODE = """meeting = Meeting(
    day="Monday",
    app="Notes",
    database_choice="PostgreSQL",
    reason="supports full-text search",
    task=Task(
        owner="Asha",
        description="write the database migration",
        due_day="Friday",
    ),
    hosting_budget_usd_per_month=500,
)
"""

JSON_TEXT = """{
  "meeting": {
    "day": "Monday",
    "app": "Notes",
    "database_choice": "PostgreSQL",
    "reason": "supports full-text search",
    "task": {
      "owner": "Asha",
      "description": "write the database migration",
      "due_day": "Friday"
    },
    "hosting_budget_usd_per_month": 500
  }
}
"""

FORMS = {
    "English": ENGLISH,
    "Hindi": HINDI,
    "Python": PYTHON_CODE,
    "JSON": JSON_TEXT,
}

# OpenAI gpt-4o-mini, standard price per 1M tokens, checked 2026-12-29
# Source: https://developers.openai.com/api/docs/pricing

INPUT_PRICE_PER_MILLION = 0.15
OUTPUT_PRICE_PER_MILLION = 0.60

enc = tiktoken.get_encoding("o200k_base")


def count_tokens(text: str) -> int:
    ids = enc.encode(text)
    return len(ids)


def input_cost(
    tokens: int, input_price_per_million: float = INPUT_PRICE_PER_MILLION
) -> float:
    return input_price_per_million * tokens / 1_000_000


for name, text in FORMS.items():
    tokens = count_tokens(text)
    chars_per_token = len(text) / tokens if tokens else 0.0
    cost = input_cost(tokens)
    print(
        f"{name:<10}"
        f"{len(text):>6} chars"
        f"{tokens:>6} tokens"
        f"{chars_per_token:>7.2f} chars/token"
        f"   ${cost:.8f}"
    )
