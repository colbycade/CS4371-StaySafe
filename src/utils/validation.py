"""Number check for LLM answers: every number in the answer must appear in the text that was sent."""

import re

NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
PLAIN_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def unsupported_numbers(answer: str, sent: str) -> list[str]:
    """Numbers in `answer` that match no number in `sent`, even after rounding to the answer's precision.

    "1,234" is read as 1234; "$180" and "12%" as 180 and 12. A date such as 2027-07-12 counts as 2027, 7 and 12.
    In `sent`, a comma can also separate CSV fields ("60,639.3" is 60 and 639.3), so both readings are allowed.
    A value exactly halfway, such as 128.5, supports both "128" and "129".
    """
    allowed = {float(n.replace(",", "")) for pattern in (NUMBER, PLAIN_NUMBER) for n in pattern.findall(sent)}
    bad = []
    for token in NUMBER.findall(answer):
        value = float(token.replace(",", ""))
        decimals = len(token.split(".")[1]) if "." in token else 0
        if not any(abs(a - value) <= 0.5 * 10**-decimals + 1e-9 for a in allowed):
            bad.append(token)
    return bad
