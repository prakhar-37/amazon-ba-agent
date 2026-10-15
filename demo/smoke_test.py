"""One cheap call to confirm the API key works and show per-call cost."""
import os
import sys

from dotenv import load_dotenv
import anthropic

load_dotenv()
key = os.getenv("ANTHROPIC_API_KEY", "")
if not key or key.startswith("PASTE_"):
    sys.exit("ANTHROPIC_API_KEY is missing or still the placeholder in .env")

model = os.getenv("MODEL_CHEAP", "claude-haiku-4-5")
client = anthropic.Anthropic(api_key=key)
resp = client.messages.create(
    model=model,
    max_tokens=20,
    messages=[{"role": "user", "content": "Reply with exactly: ok"}],
)
u = resp.usage
print("model :", resp.model)
print("reply :", resp.content[0].text)
print("tokens: in", u.input_tokens, "out", u.output_tokens)
# Haiku 4.5 list price: $1 / MTok in, $5 / MTok out
print("cost  : $%.6f" % (u.input_tokens * 1e-6 + u.output_tokens * 5e-6))
