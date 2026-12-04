import argparse
import copy
import json
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from findocs import config
from findocs.agent import Review


KEYS = config.ROOT / "corporative_docs" / "keys"


def _key(name):
    return json.loads((KEYS / f"{name}.json").read_text(encoding="utf-8"))


def bank_case(case):
    key = _key("02_p1_bank_statement")
    data = key["expected"]
    payment = next(row for row in data["transactions"] if row["document_number"] == "8714")
    amount = case["amount"]
    payment.update(amount=-amount, purpose=case.get("purpose", payment["purpose"]))
    data.update(transactions=[payment], opening_balance=amount, closing_balance=0, total_credit=0, total_debit=amount)
    return data, key["schema"]


def sources(options):
    key = _key("03_p1_invoice")
    invoice = {"id": 1, "page": key["page"], "source_file": key["source_file"],
               "status": "approved", "data": key["expected"]}
    output = []
    for option in options:
        row = copy.deepcopy(invoice)
        if option == "duplicate":
            row.update(id=2, source_file="Другая версия счета.pdf")
        elif option == "other_supplier":
            row["data"]["parties"][0].update(name="ООО «Другой поставщик»", inn="7700000001")
        elif option == "different_currency":
            row["data"]["currency"] = "EUR"
        output.append(row)
    return output


def _decision(data, scheme):
    session = Review("", data, scheme)
    return ("approved" if session.approve().get("ok") else "needs_review",
            session.reconcile_payments()["checks"])


def run():
    cases = json.loads(Path(__file__).with_name("payment_cases.json").read_text(encoding="utf-8"))
    rows = []
    for case in cases:
        data, scheme = bank_case(case)
        with patch("findocs.agent.db.lookup_supplier", return_value={"status": "found"}), \
             patch("findocs.agent.db.list_invoices", return_value=sources(case["sources"])):
            with patch("findocs.agent.payments.reconcile", return_value=[]):
                baseline, _ = _decision(data, scheme)
            status, checks = _decision(data, scheme)
        check = checks[0] if checks else {}
        difference = check.get("difference")
        expected_difference = case.get("difference")
        matches = (status == case["status"] and check.get("status") == case["check"] and
                   [source["id"] for source in check.get("sources", [])] == case["evidence"] and
                   (Decimal(difference) if difference is not None else None) ==
                   (Decimal(expected_difference) if expected_difference is not None else None))
        rows.append({"case": case["case"], "expected": case["status"], "before": baseline,
                     "after": status, "check": check, "passed": matches})
    return rows


def verify_guard():
    data, scheme = bank_case({"amount": 268914})
    with patch("findocs.agent.db.list_invoices", return_value=sources(["invoice"])):
        session = Review("", data, scheme)
        if not session.validate({"transactions[0].purpose": None}).get("applied"):
            raise AssertionError("Не применилось исправление поля для контрольного сценария")
        if session.approve().get("ok") or session.reconcile_payments()["checks"][0]["status"] != "overpayment":
            raise AssertionError("Правка назначения сняла замечание по исходным извлечённым данным")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    verify_guard()
    rows = run()
    report = {"cases": len(rows), "baseline_correct_status": sum(r["before"] == r["expected"] for r in rows),
              "passed": sum(r["passed"] for r in rows), "results": rows}
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "results"}, ensure_ascii=False))
    if report["passed"] != report["cases"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
