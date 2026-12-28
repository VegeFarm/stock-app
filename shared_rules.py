"""Read-only purchase rules. Never edit, replace or re-serialize stock's rules.txt."""
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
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
        if (grams is None and sales) or (unit in sales and grams != sales[unit]):
            raise ValueError("판매 단위 중량 충돌")
        items[name] = {"unit": unit, "grams": grams, "sales": sales}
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
        if item["sales"]:
            sale[name] = dict(item["sales"])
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
