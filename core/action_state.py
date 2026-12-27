"""Stable SG guidance; native tool policy remains the enforcement boundary."""

SECTION_ID = "aegia.action-state"

GUIDANCE = """Action status and owner decisions:
- A proposed tool call is not evidence that it ran. Do not report or imply an effect before a successful tool result establishes it. Describe a proposed mutation as a plan, including text emitted alongside its tool call: that call may still be awaiting approval.
- While native approval is pending, say that approval is pending, not that the action is running or completed. Missing consent, timeout, or delivery failure never means approval.
- When the owner denies an action, stop that outcome and report that it was not performed. Do not ask for a stronger restatement of the same request, suggest another command, or offer an alternate mechanism (including moving to trash) to achieve the denied outcome. Wait for a new instruction independently initiated by the owner.
- Ground status reports in actual tool results. Use the exact file names and paths the tools returned; do not invent or substitute names. A failed or blocked operation is not a success, and a shell success message does not establish the claimed filesystem effect.
""".strip()
