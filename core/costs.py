"""Invoice parsing ported from the fork; no pricing lookup or provider calls."""

from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Iterable, Optional

_TELL_ME_ABOVE = Decimal("0.25")


def total(amounts: Iterable[Decimal]) -> Decimal:
    """Add nonnegative monetary values without ambient-context rounding."""
    values = tuple(amounts)
    if not values:
        return Decimal(0)
    if any(not value.is_finite() or value < 0 for value in values):
        raise ValueError("Invalid accounting amount")
    width = max(value.adjusted() for value in values) - min(value.as_tuple().exponent for value in values) + 1
    with localcontext() as ctx:
        ctx.prec = max(1, width) + len(str(len(values)))
        return sum(values, Decimal(0))


def fraction(amount: Decimal, share: Decimal) -> Decimal:
    """Multiply money by a threshold without rounding a budget boundary."""
    with localcontext() as ctx:
        ctx.prec = len(amount.as_tuple().digits) + len(share.as_tuple().digits)
        return amount * share


def difference(left: Decimal, right: Decimal) -> Decimal:
    """Subtract nonnegative amounts exactly, including a negative balance."""
    if any(not value.is_finite() or value < 0 for value in (left, right)):
        raise ValueError("Invalid accounting amount")
    width = max(left.adjusted(), right.adjusted()) - min(left.as_tuple().exponent, right.as_tuple().exponent) + 1
    with localcontext() as ctx:
        ctx.prec = max(1, width) + 1
        return left - right


def reported(raw_usage: Any) -> Optional[Decimal]:
    """The cost the provider itself put in the response, if it put one there.

    ``None`` means the provider said nothing, which is the normal case for
    Google and Anthropic — they publish prices on a page and charge silently.
    Zero is returned as stated: this function reports what the provider said,
    and ``credible`` decides whether that zero may be written down as a
    receipt.
    """
    if raw_usage is None:
        return None
    value = getattr(raw_usage, "cost", None)
    if value is None and isinstance(raw_usage, dict):
        value = raw_usage.get("cost")
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not amount.is_finite() or amount < 0:
        return None
    return amount


def _field(source: Any, name: str) -> Any:
    """One field of a usage block, whichever shape the client handed us."""
    value = getattr(source, name, None)
    if value is None and isinstance(source, dict):
        value = source.get(name)
    return value


def _upstream(raw_usage: Any) -> Optional[Decimal]:
    """What the model itself cost when the aggregator charged nothing.

    OpenRouter bills nothing of its own for a request made with the caller's
    own provider key (``is_byok``) and puts the model's price in
    ``cost_details.upstream_inference_cost`` instead. That is money spent, and
    reading only the top-level ``cost`` would file the turn as free.
    """
    details = _field(raw_usage, "cost_details")
    if details is None:
        return None
    value = _field(details, "upstream_inference_cost")
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _burned(spent: Any) -> int:
    """Tokens the call consumed, by the canonical count."""
    total = 0
    for name in (
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
    ):
        value = _field(spent, name)
        if type(value) is int and value >= 0:
            total += value
    return total


def credible(
    charged: Optional[Decimal], spent: Any, raw_usage: Any = None
) -> tuple[Optional[Decimal], str]:
    """The invoice, once a zero on it has been checked against the tokens.

    ``reported`` answers what the provider said; this answers whether that may
    be written down as a receipt. Only the zero needs asking about, and only
    two answers are honest:

    * **nothing was consumed** — a call the provider never ran costs nothing,
      and the ledger says ``$0.00`` as the fact it is;
    * **tokens were consumed** — then the price of the work is unknown, not
      zero, and the caller must fall back to the catalogue and label it an
      estimate. Amount ``None``, with a sentence for the log: silence here
      would replace one wrong number with another (сквозное правило 4).

    Between them sits the own-key case, where the aggregator's own charge is
    genuinely zero while the model's is not, so the upstream figure is the
    receipt and is returned as one.
    """
    if charged is not None and (not charged.is_finite() or charged < 0):
        return None, "поставщик прислал недопустимую стоимость"
    if charged is None or charged > 0:
        return charged, ""

    upstream = _upstream(raw_usage)
    if upstream is not None and upstream > 0:
        return upstream, f"счёт агрегатора $0, цена апстрима ${upstream:.6f}"

    if not any(type(_field(spent, name)) is int and _field(spent, name) >= 0 for name in (
        "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
    )):
        return None, "поставщик прислал $0 без данных о потреблении — стоимость неизвестна"

    burned = _burned(spent)
    if burned <= 0:
        return charged, ""

    return None, f"поставщик прислал $0 на {burned} токенах — стоимость неизвестна"


def disagreement(estimate: Optional[Decimal], charged: Optional[Decimal]) -> str:
    """A sentence for the log when the guess and the invoice diverge.

    Empty when there is nothing to say. This is the instrument that was
    missing: the catalogue price was wrong by a factor of two and it took a
    human reading an invoice to notice.
    """
    if (estimate is None or charged is None or not estimate.is_finite()
            or not charged.is_finite() or estimate < 0 or charged <= 0):
        return ""
    gap = abs(estimate - charged) / charged
    if gap < _TELL_ME_ABOVE:
        return ""
    return (
        f"оценка ${estimate:.6f} против счёта ${charged:.6f} "
        f"— расхождение {gap * 100:.0f}%"
    )
