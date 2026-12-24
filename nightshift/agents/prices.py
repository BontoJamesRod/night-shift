"""US dollars per million tokens. Source: platform.claude.com/docs/en/about-claude/pricing,
checked 2026-12-25. Check again before a large run: prices change."""

CHECKED = "2026-12-25"
#                      input  5-min cache write  cache read  output
PRICES = {
    "claude-opus-5-6": (4.00, 5.00, 0.20, 20.00),
    "claude-sonnet-5-6": (2.00, 2.50, 0.10, 10.00),
    "claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50),
}
HAIKU_LONG = (0.50, 0.625, 0.05, 2.50)      # Haiku 5.5 with a prompt over 100,000 tokens
DEFAULT_MODEL = "claude-sonnet-5-6"


def cost(model: str, usage: dict) -> float:
    if model not in PRICES:
        return 0.0              # an open model on your own machine: no bill
    prompt = usage["input"] + usage["cache_write"] + usage["cache_read"]
    p = HAIKU_LONG if model == "claude-haiku-5-5" and prompt > 100_000 else PRICES[model]
    return (usage["input"] * p[0] + usage["cache_write"] * p[1] + usage["cache_read"] * p[2] + usage["output"] * p[3]) / 1e6


def most_it_could_cost(model: str, prompt_chars: int, max_tokens: int) -> float:
    """Deliberately high: two characters per token, nothing cached, every output token used."""
    return cost(model, {"input": 0, "cache_write": prompt_chars // 2 + 500, "cache_read": 0, "output": max_tokens})
