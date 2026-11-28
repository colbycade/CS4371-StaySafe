"""Number check for LLM answers: every number in the answer must appear in the text that was sent."""

import re

NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")


def unsupported_numbers(answer: str, sent: str) -> list[str]:
    """Numbers in `answer` that match no number in `sent`, even after rounding to the answer's precision.

    "1,234" is read as 1234; "$180" and "12%" as 180 and 12. A date such as 2027-07-12 counts as 2027, 7 and 12.
    """
    allowed = [float(n.replace(",", "")) for n in NUMBER.findall(sent)]
    bad = []
    for token in NUMBER.findall(answer):
        value = float(token.replace(",", ""))
        decimals = len(token.split(".")[1]) if "." in token else 0
        if not any(abs(round(a, decimals) - value) < 1e-9 for a in allowed):
            bad.append(token)
    return bad
