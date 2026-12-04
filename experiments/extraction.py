import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

from findocs import config, evaluate


TITLES = {
    "company_card": r"карточка (?:предприятия|организации)", "order": r"приказ\b",
    "bank_statement": r"(?:клиентская )?выписка\b", "branch_report": r"сводный отч[её]т по филиалам",
    "invoice": r"сч[её]т\s*(?:на оплату\s*)?(?:по договору\s*)?№",
    "transfer_document": r"(?:торг-12|товарная накладная|универсальный передаточный документ)",
    "service_act": r"акт\s*(?:№|оказанных услуг)", "placement_registry": r"реестр размещений",
    "contract": r"договор спонсорской поддержки", "contract_appendix": r"план и смета",
    "participants_list": r"список участников", "tax_invoice": r"сч[её]т-фактура",
    "payment_order": r"плат[её]жное поручение", "reconciliation_act": r"акт сверки",
    "transport_order": r"договор-заявка", "vehicle_transfer_act": r"акт при[её]ма-передачи",
    "insurance_policy": r"полис\b", "power_of_attorney": r"доверенность\b", "waybill": r"путевой лист",
}
DATE = re.compile(r"\b(\d{1,2})[.](\d{1,2})[.](\d{4})\b|\b(\d{1,2})[»\s]+([а-я]+)\s+(\d{4})\b", re.I)
ORG = re.compile(r'(?:ООО|ПАО|АО|ЗАО)\s*[«\"]([^»\"\n]+)[»\"]', re.I)
TOTAL = re.compile(r"^(?:всего к оплате|итого к оплате|итого с ндс|сумма к оплате|всего с ндс|итого)\s*[:|]?\s*(\d[\d \u00a0]*[.,]\d{2})", re.I)


def _date(text):
    for match in DATE.finditer(text):
        day, month, year, word_day, word_month, word_year = match.groups()
        if word_month and word_month.lower() in evaluate.MONTHS:
            day, month, year = word_day, evaluate.MONTHS.index(word_month.lower()) + 1, word_year
        if day:
            try:
                return date(int(year), int(month), int(day)).isoformat()
            except ValueError:
                continue
    return None


def rules(text):
    lines = [line.strip().strip("*").strip() for line in text.splitlines() if line.strip()]
    heading = ""
    document_type = None
    for line in lines[:28]:
        for kind, pattern in TITLES.items():
            if re.match(pattern, line, re.I):
                document_type, heading = kind, line
                break
        if document_type:
            break
    number = re.search(r"№\s*([\w/-]+)", heading)
    org = ORG.search(text)
    inn = re.search(r"\bИНН\s*[:|]?\s*(\d{10,12})\b", text[org.start():org.end() + 150] if org else "", re.I)
    amounts = [match[1] for line in lines if (match := TOTAL.match(line))]
    return {"document_type": document_type, "document_number": number[1] if number else None,
            "document_date": _date(heading) or _date("\n".join(lines[:14])),
            "name": org.group(0) if org else None, "inn": inn[1] if inn else None,
            "total": float(re.sub(r"\s", "", amounts[0]).replace(",", ".")) if amounts else None}


def fields(data, party_role=None):
    data = data or {}
    parties = data.get("parties") or []
    party = next((item for item in parties if item.get("role") == party_role), {}) if party_role else (parties or [{}])[0]
    return {"document_type": data.get("document_type"), "document_number": data.get("document_number"),
            "document_date": data.get("document_date"), "name": party.get("name"), "inn": party.get("inn"),
            "total": (data.get("totals") or {}).get("total")}


def run(keys_dir, results_dir, start, fresh, snapshot=None):
    if fresh:
        from findocs.extract import extract
    summary = {method: Counter() for method in ("expected", "rules", "llm")}
    records = []
    keys = [path for path in sorted(keys_dir.glob("*_p*.json")) if int(path.name[:2]) >= start]
    if not keys:
        raise ValueError("Набор оценки пуст")
    for path in keys:
        key = json.loads(path.read_text(encoding="utf-8"))
        directory = results_dir / Path(key["source_file"]).stem
        ocr_bytes = (snapshot[path.stem].encode("utf-8") if snapshot is not None
                     else (directory / f"p{key['page']}.ocr.txt").read_bytes())
        text = ocr_bytes.decode("utf-8")
        if fresh:
            extraction = extract(text)
            if extraction.errors:
                print(f"{path.stem}: результат не прошёл схему", flush=True)
            raw = extraction.data
        else:
            raw = json.loads((directory / f"p{key['page']}.json").read_text(encoding="utf-8"))["extracted"]
        role = (key["expected"].get("parties") or [{}])[0].get("role")
        expected = fields(key["expected"], role)
        answers = {"rules": rules(text), "llm": fields(raw, role)}
        differences = {}
        for field, target in expected.items():
            if target is None:
                continue
            summary["expected"][field] += 1
            for method, answer in answers.items():
                value = answer[field]
                if evaluate._same(target, value, False):
                    summary[method][field] += 1
                else:
                    differences.setdefault(field, {"expected": target})[method] = value
        records.append({"case": path.stem, "ocr_sha256": hashlib.sha256(ocr_bytes).hexdigest(), "differences": differences})
        if fresh:
            print(path.stem, flush=True)
    return {"pages": len(records), "mode": "fresh" if fresh else "cached", "model": config.DEEPSEEK_MODEL,
            "counts": {method: {"total": sum(values.values()), "fields": dict(values)} for method, values in summary.items()},
            "documents": records}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--start", type=int, default=6)
    parser.add_argument("--results", type=Path, default=config.RESULTS_DIR)
    parser.add_argument("--ocr-snapshot", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.ocr_snapshot and not args.fresh:
        parser.error("Используйте --ocr-snapshot с --fresh, чтобы оба способа получили один и тот же OCR")
    snapshot = json.loads(args.ocr_snapshot.read_text(encoding="utf-8")) if args.ocr_snapshot else None
    report = run(config.ROOT / "corporative_docs" / "keys", args.results, args.start, args.fresh, snapshot)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "documents"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
