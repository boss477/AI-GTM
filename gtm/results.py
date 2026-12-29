"""Which messages get replies. Dry runs are kept apart because nobody received them."""

from typing import Any

ANSWERED = frozenset({"replied", "meeting"})
OUTCOMES = ("replied", "meeting", "bounced", "unsubscribed")


def summarize(sent: list[dict[str, Any]]) -> dict[str, Any]:
    """`sent` holds the emails of one mode, oldest first, each with its set of outcomes."""
    seen: dict[str, int] = {}
    messages = []
    for item in sent:
        address = item["recipient"].lower()
        seen[address] = seen.get(address, 0) + 1
        messages.append(
            {
                **item,
                "position": seen[address],
                "outcomes": [name for name in OUTCOMES if name in item["outcomes"]],
                "answered": bool(ANSWERED & set(item["outcomes"])),
            }
        )
    positions = sorted({message["position"] for message in messages})
    return {
        "total": count(messages),
        "by_position": [
            {"position": n, **count([m for m in messages if m["position"] == n])} for n in positions
        ],
        "messages": messages[::-1],
    }


def count(messages: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "sent": len(messages),
        "answered": sum(message["answered"] for message in messages),
        **{name: sum(name in message["outcomes"] for message in messages) for name in OUTCOMES},
    }
