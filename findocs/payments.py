import re
from decimal import Decimal


DOCUMENT_TYPES = {"bank_statement", "payment_order"}
INVOICE_REFERENCE = re.compile(
    r"\bсч[её]т(?:а|у|ом)?\s+(?:на\s+оплату\s+)?(?:№\s*|N\s+)?"
    r"([\w/-]*\d[\w/–-]*)(?![\w/–-])", re.IGNORECASE,
)
LOOKALIKE = str.maketrans("авекмнорстух", "abekmhopctyx")
INVOICE_SELLER_ROLES = {"supplier", "issuer", "contractor", "lessor", "insurer"}


def _number(value: str) -> str:
    return re.sub(r"\s+", "", value.casefold()).replace("–", "-").translate(LOOKALIKE)


def _name(value: str) -> str:
    value = re.sub(r"\b(?:ооо|ао|пао|зао|ип)\b", "", value.casefold())
    return re.sub(r"[\W_]", "", value)


def _references(text: str | None) -> list[str]:
    return list(dict.fromkeys(INVOICE_REFERENCE.findall(text or "")))


def _payments(data: dict):
    if data.get("document_type") == "bank_statement":
        for index, row in enumerate(data.get("transactions") or []):
            if row.get("amount") is not None and row["amount"] < 0:
                refs = _references(row.get("purpose"))
                if refs:
                    yield f"transactions[{index}].amount", refs, row.get("counterparty"), None, -row["amount"]
    elif data.get("document_type") == "payment_order":
        refs = _references(data.get("purpose"))
        if refs:
            payee = next((p for p in data.get("parties") or [] if p.get("role") == "payee"), {})
            yield "totals.total", refs, payee.get("name"), payee.get("inn"), (data.get("totals") or {}).get("total")


def _seller_matches(data: dict, name: str | None, inn: str | None) -> bool:
    for seller in data.get("parties") or []:
        if seller.get("role") not in INVOICE_SELLER_ROLES:
            continue
        if inn and seller.get("inn"):
            if inn == seller["inn"]:
                return True
        elif name and seller.get("name") and _name(name) == _name(seller["name"]):
            return True
    return False


def _money(value: Decimal) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def reconcile(data: dict, load_invoices) -> list[dict]:
    payments = list(_payments(data))
    if not payments:
        return []
    invoices = load_invoices()
    results = []
    currency = data.get("currency")
    for field, refs, name, inn, amount in payments:
        result = {"field": field, "references": refs, "counterparty": name, "currency": currency,
                  "payment_amount": amount, "sources": []}
        numbers = {_number(ref) for ref in refs}
        candidates = [row for row in invoices
                      if _number((row["data"] or {}).get("document_number") or "") in numbers
                      and _seller_matches(row["data"], name, inn)]
        for row in candidates:
            invoice = row["data"]
            result["sources"].append({
                "id": row["id"], "source_file": row["source_file"], "page": row["page"],
                "status": row["status"], "number": invoice["document_number"],
                "currency": invoice.get("currency"), "amount": (invoice.get("totals") or {}).get("total"),
            })
        if len(numbers) > 1 or len(candidates) > 1:
            result.update(status="ambiguous", message="У платежа несколько возможных счетов. Уточните, какой счёт оплачен.")
        elif not candidates:
            result.update(status="missing_invoice", message=f"Счёт {refs[0]} для этого получателя не найден среди обработанных документов.")
        else:
            source = result["sources"][0]
            if amount is None or source["amount"] is None or not currency or currency != source["currency"]:
                result.update(status="incomplete", message=f"Для сверки со счётом {refs[0]} нужна сумма и совпадающая валюта в обоих документах.")
            else:
                difference = Decimal(str(amount)) - Decimal(str(source["amount"]))
                result["difference"] = str(difference)
                if difference > 0:
                    result.update(status="overpayment", message=f"Платёж по счёту {refs[0]} больше суммы счёта на {_money(difference)} {currency}.")
                elif difference < 0:
                    result.update(status="partial_payment", message=f"Платёж по счёту {refs[0]} меньше суммы счёта на {_money(-difference)} {currency}. Уточните, была ли это частичная оплата.")
                else:
                    result.update(status="matched", message=f"Сумма платежа совпадает с суммой счёта {refs[0]}.")
        results.append(result)
    return results
