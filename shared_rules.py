"""Read-only purchase rules. Never edit, replace or re-serialize stock's rules.txt."""
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import gcd, lcm
from pathlib import Path
import hashlib
import json
import os
import re
import tempfile

COUNT_UNITS = ("팩", "개", "박스", "통", "단", "봉")


@dataclass(frozen=True)
class Snapshot:
    version: str = ""
    items: dict = field(default_factory=dict)
    stale: bool = False
    warning: str = ""

    @property
    def enabled(self):
        return bool(self.version)

    @property
    def counted(self):
        return {name: item["unit"] for name, item in self.items.items() if item["grams"] is None}


def _grams(value):
    try:
        weight = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("기준 중량 오류") from None
    if not weight.is_finite() or not Decimal("0") < weight <= Decimal("1000000000"):
        raise ValueError("기준 중량 오류")
    return weight


class UnitRatios(dict):
    """Relative integer sizes. A weight is allowed only if present in this map."""
    relative = True

    @property
    def basis(self):
        return next((unit for unit, n in self.items() if n == 1), "환산수량")


class LinkedWeights(dict):
    """Keep ordinary gram values for display, plus exact ratios for calculations."""


def _decimal(ratio):
    return Decimal(ratio.numerator) / Decimal(ratio.denominator)


def _resolve(unit, grams, sales, raw_links):
    """Resolve 1 A = n B in either direction, without rounding intermediate ratios."""
    if not isinstance(raw_links, list) or len(raw_links) > 5:
        raise ValueError("상품당 수량 환산은 최대 5개입니다.")
    links, seen = [], set()
    for raw in raw_links:
        if not isinstance(raw, dict):
            raise ValueError("수량 환산 형식 오류")
        a, b = raw.get("from"), raw.get("to")
        if a not in COUNT_UNITS or b not in COUNT_UNITS or a == b:
            raise ValueError("수량 환산 단위 오류")
        pair = frozenset((a, b))
        if pair in seen:
            raise ValueError("수량 환산 단위 중복")
        seen.add(pair)
        amount = _grams(raw.get("amount"))
        if amount < Decimal("0.00000001"):
            raise ValueError("수량 환산값이 너무 작습니다.")
        links.append({"from": a, "to": b, "amount": amount})

    known = {u: Fraction(v) for u, v in sales.items()}
    if grams is not None:
        if unit in known and known[unit] != grams:
            raise ValueError("판매 단위 중량 충돌")
        known[unit] = Fraction(grams)
    weighted = bool(known)
    if not weighted:
        known[unit] = Fraction(1)
    for _ in range(len(links) + 1):
        before = len(known)
        for link in links:
            a, b = link["from"], link["to"]
            amount = Fraction(link["amount"])
            if a in known and b in known:
                if known[a] != known[b] * amount:
                    raise ValueError("수량과 중량 환산이 일치하지 않습니다.")
            elif a in known:
                known[b] = known[a] / amount
            elif b in known:
                known[a] = known[b] * amount
        if len(known) == before:
            break
    if unit not in known or any(a not in known or b not in known for a, b in seen):
        raise ValueError("합계 기준에 연결되지 않은 수량 환산이 있습니다.")
    if weighted:
        sizes = LinkedWeights({u: _decimal(v) for u, v in known.items()})
        grams = sizes.pop(unit)
        known.update(g=Fraction(1), kg=Fraction(1000))
    if links or not weighted:
        # Scale all dimensions together. Preserve 1/150 and repeating
        # weights such as 1,000g divided over six pieces without rounding.
        scale = lcm(*(v.denominator for v in known.values()))
        nums = {u: int(v * scale) for u, v in known.items()}
        divisor = gcd(*nums.values())
        ratios = UnitRatios({u: Decimal(v // divisor) for u, v in nums.items()})
        if weighted:
            sizes.ratios = ratios
        else:
            sizes = ratios
    return {"unit": unit, "grams": grams, "sales": sales, "links": links, "factors": sizes}


def count_total(totals, target, factors, render):
    if set(totals) - set(factors):
        raise ValueError(f"{target} 단위로 환산할 수 없습니다. 매입관리의 판매 규격을 확인하세요.")
    total = sum((Fraction(q) * Fraction(factors[u]) for u, q in totals.items()), Fraction(0))
    steps = []
    for u, q in totals.items():
        ratio = Fraction(factors[u]) / Fraction(factors[target])
        part = f"{render(q)}{u}"
        if ratio.numerator != 1:
            part += f" × {ratio.numerator}"
        if ratio.denominator != 1:
            part += f" ÷ {ratio.denominator}"
        steps.append(part)
    return _decimal(total / Fraction(factors[target])), steps


def parse(payload):
    """Validate the entire response before any item from it can take effect."""
    if not isinstance(payload, dict) or type(payload.get("enabled")) is not bool:
        raise ValueError("환산규칙 응답 오류")
    if not payload["enabled"]:
        return Snapshot()
    version = payload.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", version):
        raise ValueError("환산규칙 버전 오류")
    if not isinstance(payload.get("rules"), list):
        raise ValueError("환산규칙 목록 오류")
    items = {}
    aliases = set()
    for row in payload["rules"]:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise ValueError("상품명 오류")
        name = row["name"].strip()
        if not name or any(ch in name for ch in "\r\n") or name.lower() in aliases:
            raise ValueError("중복 또는 빈 상품명")
        aliases.add(name.lower())
        unit = row.get("unit")
        if unit not in (*COUNT_UNITS, "kg") or "grams" not in row:
            raise ValueError("합계 단위 오류")
        grams = None if row["grams"] is None else _grams(row["grams"])
        if unit == "kg":
            if grams not in (None, Decimal(1000)):
                raise ValueError("kg 환산 오류")
            grams = Decimal(1000)
        sales = row.get("sales")
        if not isinstance(sales, dict) or any(u not in COUNT_UNITS for u in sales):
            raise ValueError("판매 단위 오류")
        sales = {u: _grams(g) for u, g in sales.items()}
        items[name] = _resolve(unit, grams, sales, row.get("links", []))
    return Snapshot(version, items)


def save_json_atomic(path, payload):
    # Concurrent Streamlit sessions must never share the same temporary file.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".unit-rules-", delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            json.dump(payload, tmp, ensure_ascii=False, allow_nan=False)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def fetch(bridge, directory):
    off = os.getenv("SHARED_RULES_ENABLED", "1").strip().lower() in ("0", "off", "false", "no")
    if off or not bridge.ENABLED:
        return Snapshot()
    address = hashlib.sha256(bridge.URL.encode()).hexdigest()[:20]
    path = Path(directory) / ("unit-rules-" + address + ".json")
    try:
        payload = bridge.api("unit-rules")
        current = parse(payload)
    except (ValueError, RuntimeError, OSError):
        try:
            previous = parse(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return Snapshot(warning="공유 규칙을 불러오지 못해 기존 stock 설정을 사용합니다.")
        if previous.enabled:
            return Snapshot(previous.version, previous.items, stale=True,
                            warning="매입관리 연결을 확인하세요. 마지막 동기화 규칙을 사용합니다. 재고등록은 잠시 중지됩니다.")
        return Snapshot()
    try:
        if current.enabled:
            save_json_atomic(path, payload)
        else:
            # Intentional server opt-out supersedes any old cache.
            path.unlink(missing_ok=True)
    except OSError:
        return Snapshot(current.version, current.items, warning="공유 규칙을 디스크에 저장하지 못했습니다.")
    return current


def merge(text, shared, read_local):
    """Replace both groups for the named items only, including deleted sale factors."""
    if not shared.enabled:
        return read_local(text)
    managed = {name.lower() for name in shared.items}
    local = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff").removeprefix("# sale_unit:").strip()
        fields = line.split(",")
        # Keep row numbers stable for errors in unrelated local rules.
        local.append("" if len(fields) >= 2 and fields[1].strip().lower() in managed else raw)
    expression, sale, errors = read_local("\n".join(local))
    for name, item in shared.items.items():
        if item["grams"] is not None:
            expression[name] = {item["unit"]: item["grams"]}
        if item["factors"]:
            sale[name] = item["factors"]
    return expression, sale, errors


def differences(text, shared, read_local):
    """Weight for the output unit also applies to an identical sale unit."""
    expression, sale, _ = read_local(text)
    expression = {k.lower(): v for k, v in expression.items()}
    sale = {k.lower(): v for k, v in sale.items()}
    changed = []
    for name, item in shared.items.items():
        key = name.lower()
        if key not in expression and key not in sale:
            continue
        old_output = expression.get(key) or {"kg": Decimal(1000)}
        new_output = {item["unit"]: item["grams"]}
        if old_output != new_output or {**old_output, **sale.get(key, {})} != {**new_output, **item["sales"]}:
            changed.append(name)
    return sorted(changed)
