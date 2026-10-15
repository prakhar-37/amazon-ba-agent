"""List model ids this API key can use, and try a 1-token call on each Sonnet 4.5 candidate."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import anthropic  # noqa: E402
import config  # noqa: E402

client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
print("models visible to this key:")
for m in client.models.list(limit=100):
    print("  ", m.id)

for cand in ("claude-sonnet-4-5", "claude-sonnet-4-5-20250929"):
    try:
        n = client.messages.count_tokens(model=cand, messages=[{"role": "user", "content": "x"}]).input_tokens
        print(f"count_tokens OK  {cand} ({n} tokens)")
    except Exception as exc:  # noqa: BLE001
        print(f"count_tokens FAIL {cand}: {str(exc)[:120]}")
